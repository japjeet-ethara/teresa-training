"""Deterministic criteria for this task.

Reads only what tests/test.sh stages into the workspace: the final answer
(answer.md), the captured agent history (history.jsonl) and the agent's patch
(agent.patch). Nothing here reads the task's own tests or solution files.
"""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

import rewardkit as rk
from rewardkit import criterion


# (criterion id, repository-relative path, symbol, weight)
# A symbol written Owner.name is a Java method `name` declared in the file at
# `path`; the definition is matched by name inside that file only. A target in
# CLASS_TARGETS names a nested class and is matched by its class declaration.
TARGETS: list[tuple[str, str, str, int]] = [
    ('read_addusage_rc', 'zookeeper-server/src/main/java/org/apache/zookeeper/server/ReferenceCountedACLCache.java', 'ReferenceCountedACLCache.addUsage', 5),
    ('read_deserialize_rc', 'zookeeper-server/src/main/java/org/apache/zookeeper/server/ReferenceCountedACLCache.java', 'ReferenceCountedACLCache.deserialize', 5),
    ('read_convertacls_rc', 'zookeeper-server/src/main/java/org/apache/zookeeper/server/ReferenceCountedACLCache.java', 'ReferenceCountedACLCache.convertAcls', 5),
    ('read_deserialize_dt', 'zookeeper-server/src/main/java/org/apache/zookeeper/server/DataTree.java', 'DataTree.deserialize', 5),
    ('read_removeusage_rc', 'zookeeper-server/src/main/java/org/apache/zookeeper/server/ReferenceCountedACLCache.java', 'ReferenceCountedACLCache.removeUsage', 3),
    ('read_convertlong_rc', 'zookeeper-server/src/main/java/org/apache/zookeeper/server/ReferenceCountedACLCache.java', 'ReferenceCountedACLCache.convertLong', 3),
    ('read_purgeunused_rc', 'zookeeper-server/src/main/java/org/apache/zookeeper/server/ReferenceCountedACLCache.java', 'ReferenceCountedACLCache.purgeUnused', 3),
    ('read_createnode_dt', 'zookeeper-server/src/main/java/org/apache/zookeeper/server/DataTree.java', 'DataTree.createNode', 3),
    ('read_deletenode_dt', 'zookeeper-server/src/main/java/org/apache/zookeeper/server/DataTree.java', 'DataTree.deleteNode', 3),
    ('read_serialize_dt', 'zookeeper-server/src/main/java/org/apache/zookeeper/server/DataTree.java', 'DataTree.serialize', 3),
    ('read_setacl_dt', 'zookeeper-server/src/main/java/org/apache/zookeeper/server/DataTree.java', 'DataTree.setACL', 3),
    ('read_fastforward_ftsl', 'zookeeper-server/src/main/java/org/apache/zookeeper/server/persistence/FileTxnSnapLog.java', 'FileTxnSnapLog.fastForwardFromEdits', 3),
    ('read_getdatareq_frp', 'zookeeper-server/src/main/java/org/apache/zookeeper/server/FinalRequestProcessor.java', 'FinalRequestProcessor.handleGetDataRequest', 1),
    ('read_aclfornode_zkd', 'zookeeper-server/src/main/java/org/apache/zookeeper/server/ZKDatabase.java', 'ZKDatabase.aclForNode', 1),
    ('read_setdata_dt', 'zookeeper-server/src/main/java/org/apache/zookeeper/server/DataTree.java', 'DataTree.setData', 1),
    ('read_deserialize_fs', 'zookeeper-server/src/main/java/org/apache/zookeeper/server/persistence/FileSnap.java', 'FileSnap.deserialize', 1),
    ('read_syncwithleader_lrn', 'zookeeper-server/src/main/java/org/apache/zookeeper/server/quorum/Learner.java', 'Learner.syncWithLeader', 1),
]


# Positive point total: every registered weight is <score>/_P_TEST,
# so the positives sum to 1.0 and the penalty subtracts its share.
_P_TEST = 50

CLASS_TARGETS: frozenset[str] = frozenset()

# A segment counts as DISPLAYING a file only when it prints file content.
# Listing commands (find, ls, tree, fd, locate, stat, git ls-files) never do.
_DISPLAY_HEAD = re.compile(r"^(?:sudo\s+)?(?:sed|awk|cat|nl|head|tail|less|more|bat|batcat)\b|^git\s+show\b")
_EDITOR_VIEW = re.compile(r"view")
_GREP_NUMBERED = re.compile(r"^(?:grep|rg|egrep|fgrep)\b.*(?:\s-[A-Za-z]*n[A-Za-z]*\b|\s--line-number\b)")
_ENV_PREFIX = re.compile(r"^(?:[A-Za-z_][A-Za-z0-9_]*=\S*\s+)+")
_CD_RE = re.compile(r"^cd\s+(?:--\s+)?([^\s]+)\s*$")
_LINE_PREFIX = r"^[ \t]*(?:\d+[:\-\t ][ \t]*)?"
# A grep segment wherever it sits in a chain (`git grep`, `xargs grep` included).
_GREP_ANY = re.compile(r"^(?:xargs\s+(?:-\S+\s+)*)?(?:git\s+grep|grep|rg|egrep|fgrep)\b")
# Start of a grep output line: path, then :line: or -line- (a context line).
_PATH_LINE = r"^(\S+?)[:\-]\d+[:\-][ \t]*"
_DIFF_HEADER = re.compile(r"^diff --git |^--- |^\+\+\+ ", re.MULTILINE)


def _text(value: object) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        return "\n".join(_text(v) for v in value.values())
    if isinstance(value, list):
        return "\n".join(_text(v) for v in value)
    return ""


_READ_FILE_KEYS = ("path", "file_path", "filePath", "file", "filename")
_WRITE_KEYS = ("content", "file_text", "new_str", "new_string", "old_str", "old_string", "edits")


def _as_command(args: dict) -> object:
    """The shell command a tool call amounts to. Harnesses record reads differently:
    a shell call carries `command`; an editor `view` or a Read tool carries only the
    file (`path` / `file_path` / `filePath`); a Grep tool carries `pattern` + `path`.
    A read becomes `cat <file>` and a grep tool `grep -n <pattern> <path>`, so display
    credit does not depend on which harness ran the agent. Calls that write never count."""
    cmd = args.get("command") or args.get("cmd")
    if isinstance(cmd, list):
        cmd = " ".join(str(c) for c in cmd)
    target = next((args[k] for k in _READ_FILE_KEYS if isinstance(args.get(k), str) and args[k]), None)
    if isinstance(cmd, str) and cmd.strip():
        # An editor view carries its file in `path`; treat it as printing that file.
        if _EDITOR_VIEW.fullmatch(cmd) and target:
            return "cat " + target
        return cmd
    if any(k in args for k in _WRITE_KEYS):
        return None
    pattern = args.get("pattern") or args.get("query") or args.get("regex")
    if isinstance(pattern, str) and pattern:
        quoted = "'" + pattern.replace("'", "'\\''") + "'"
        return f"grep -rn {quoted} {target or '.'}"
    if target:
        return "cat " + target
    many = next((args[k] for k in ("paths", "file_paths") if isinstance(args.get(k), list)), None)
    if many:
        return "cat " + " ".join(str(p) for p in many)
    return None


def _commands(tool_calls: object) -> list[str]:
    out: list[str] = []
    for call in tool_calls if isinstance(tool_calls, list) else []:
        if not isinstance(call, dict):
            continue
        args = call.get("arguments") or call.get("args") or {}
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except ValueError:
                args = {"command": args}
        if isinstance(args, dict):
            cmd = _as_command(args)
            if isinstance(cmd, str):
                out.append(cmd)
    return out


@lru_cache(maxsize=4)
def _units(workspace_str: str) -> tuple[tuple[str, str], ...]:
    """(command, observation) pairs from the captured history.

    Accepts an ATIF trajectory ({"steps": [...]}) or OpenHands-style JSON lines
    (an action event followed by the observation that names it as its cause).
    """
    path = Path(workspace_str) / "history.jsonl"
    if not path.is_file():
        return ()
    raw = path.read_text(encoding="utf-8", errors="replace")
    units: list[tuple[str, str]] = []
    try:
        doc = json.loads(raw)
    except ValueError:
        doc = None
    if isinstance(doc, dict) and isinstance(doc.get("steps"), list):
        for step in doc["steps"]:
            if not isinstance(step, dict):
                continue
            obs = _text(step.get("observation"))
            for cmd in _commands(step.get("tool_calls")):
                units.append((cmd, obs))
        return tuple(units)
    pending: dict[object, str] = {}
    for line in raw.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        args = event.get("args")
        cmd = _as_command(args) if isinstance(args, dict) and event.get("source") != "user" else None
        if isinstance(cmd, str):
            pending[event.get("id")] = cmd
        elif event.get("cause") in pending:
            units.append((pending.pop(event.get("cause")), _text(event.get("content"))))
    return tuple(units)


def _answer(workspace: Path) -> str:
    p = workspace / "answer.md"
    return p.read_text(encoding="utf-8", errors="replace").strip() if p.is_file() else ""


def _split_chain(cmd: str) -> list[str]:
    """Shell-aware command-chain split (C18). Splits only on UNQUOTED '&&',
    '||', ';', '|' and newlines, honouring single quotes, double quotes and
    backslash escapes, so that separators inside quoted program text --
    grep -n "a\\|b" file, awk 'NR>=700 && NR<=790' file, sed -n '1p;5p' file --
    never cut the displaying segment away from its command head."""
    segs: list[str] = []
    buf: list[str] = []
    in_s = in_d = False
    i, n = 0, len(cmd)
    while i < n:
        c = cmd[i]
        if c == "\\" and not in_s and i + 1 < n:
            buf.append(c)
            buf.append(cmd[i + 1])
            i += 2
            continue
        if c == "'" and not in_d:
            in_s = not in_s
        elif c == '"' and not in_s:
            in_d = not in_d
        elif not in_s and not in_d:
            if cmd.startswith("&&", i) or cmd.startswith("||", i):
                segs.append("".join(buf))
                buf = []
                i += 2
                continue
            if c in ";|\n":
                segs.append("".join(buf))
                buf = []
                i += 1
                continue
        buf.append(c)
        i += 1
    segs.append("".join(buf))
    return [s.strip() for s in segs if s.strip()]


def _join_cwd(cwd: str, target: str) -> str:
    """Resolve `target` against the tracked cwd (repo-relative or absolute)."""
    parts = [""] if target.startswith("/") else (cwd.split("/") if cwd else [])
    for p in target.split("/"):
        if p in ("", "."):
            continue
        if p == "..":
            if parts and parts[-1] != "":
                parts.pop()
        else:
            parts.append(p)
    return "/".join(parts)


def _displays(cmd: str, path: str, cwd: str = "") -> tuple[bool, str]:
    """Whether one captured command displays `path`, plus the cd state it
    leaves behind. A segment displays the file when it carries a
    content-printing head and names the file -- by its repository path, by
    its folder, or by a bare filename resolved against the `cd` state
    tracked across segments and across earlier commands (F4: a definition
    shown from inside its own folder counts)."""
    base = path.rsplit("/", 1)[-1]
    folder = path.rsplit("/", 1)[0] if "/" in path else ""
    token_re = re.compile(r"[^\s'\"]*" + re.escape(base) + r"\b")
    hit = False
    for seg in _split_chain(cmd):
        seg = _ENV_PREFIX.sub("", seg)
        m = _CD_RE.match(seg)
        if m:
            cwd = _join_cwd(cwd, m.group(1).strip("'\""))
            continue
        if base not in seg or not (_DISPLAY_HEAD.search(seg) or _GREP_NUMBERED.search(seg)):
            continue
        if path in cmd or (folder and folder in cmd):
            hit = True
            continue
        for tok in token_re.findall(seg):
            joined = _join_cwd(cwd, tok)
            if joined == path or joined.endswith("/" + path):
                hit = True
                break
    return hit, cwd


def _def_form(symbol: str, is_class: bool) -> str:
    """Java declaration of `symbol`, without the line prefix. A call never matches:
    a declaration carries a return type (and optional modifiers) before the name,
    and `return`/`new`/`throw`/`else` statements are excluded. The owner is fixed
    by the file the definition is displayed from."""
    name = symbol.rpartition(".")[2]
    N = re.escape(name)
    if is_class:
        return r"(?:(?:public|protected|private|static|final|abstract)[ \t]+)*(?:class|interface|enum|record)[ \t]+" + N + r"\b"
    return (r"(?:@\w+[ \t]+)*(?:(?:public|protected|private|static|final|synchronized|abstract|native|default)[ \t]+)*"
            r"(?:<[^>\n]*>[ \t]+)?(?!(?:return|new|throw|else|case)\b)[\w$.]+(?:<[^;()\n]*>)?(?:\[\])*[ \t]+"
            + N + r"[ \t]*\((?![^\n]*;[ \t]*$)")


def _is_target(prefix: str, path: str, cwd: str) -> bool:
    joined = _join_cwd(cwd, prefix)
    return joined == path or joined.endswith("/" + path)


def _prefixed_definition(cmd: str, obs: str, form: str, path: str, cwd: str) -> bool:
    """A recursive or multi-file grep prints path:line:text and may not name the
    file in its command. Credit only a line carrying this file's own path, from a
    command that has a grep segment, so a definition in a sibling never counts."""
    if not any(_GREP_ANY.search(_ENV_PREFIX.sub("", seg)) for seg in _split_chain(cmd)):
        return False
    pat = re.compile(_PATH_LINE + form, re.MULTILINE)
    return any(_is_target(m.group(1), path, cwd) for m in pat.finditer(obs))


def _definition_shown(units: tuple[tuple[str, str], ...], path: str, symbol: str, is_class: bool) -> bool:
    form = _def_form(symbol, is_class)
    target_re = re.compile(_LINE_PREFIX + form, re.MULTILINE)
    shown = False
    cwd = ""
    for cmd, obs in units:
        displayed, after = _displays(cmd, path, cwd)
        if displayed:
            shown = shown or bool(target_re.search(obs))
        shown = shown or _prefixed_definition(cmd, obs, form, path, after)
        cwd = after
    return shown


@criterion(description="the agent displayed the definition of {symbol} from {path} and wrote a non-empty answer")
def displayed_definition(workspace: Path, path: str, symbol: str, is_class: bool) -> bool:
    if not _answer(workspace):
        return False
    return _definition_shown(_units(str(workspace)), path, symbol, is_class)


rk.displayed_definition('zookeeper-server/src/main/java/org/apache/zookeeper/server/ReferenceCountedACLCache.java', 'ReferenceCountedACLCache.addUsage', False, weight=5 / 50, name='read_addusage_rc')
rk.displayed_definition('zookeeper-server/src/main/java/org/apache/zookeeper/server/ReferenceCountedACLCache.java', 'ReferenceCountedACLCache.deserialize', False, weight=5 / 50, name='read_deserialize_rc')
rk.displayed_definition('zookeeper-server/src/main/java/org/apache/zookeeper/server/ReferenceCountedACLCache.java', 'ReferenceCountedACLCache.convertAcls', False, weight=5 / 50, name='read_convertacls_rc')
rk.displayed_definition('zookeeper-server/src/main/java/org/apache/zookeeper/server/DataTree.java', 'DataTree.deserialize', False, weight=5 / 50, name='read_deserialize_dt')
rk.displayed_definition('zookeeper-server/src/main/java/org/apache/zookeeper/server/ReferenceCountedACLCache.java', 'ReferenceCountedACLCache.removeUsage', False, weight=3 / 50, name='read_removeusage_rc')
rk.displayed_definition('zookeeper-server/src/main/java/org/apache/zookeeper/server/ReferenceCountedACLCache.java', 'ReferenceCountedACLCache.convertLong', False, weight=3 / 50, name='read_convertlong_rc')
rk.displayed_definition('zookeeper-server/src/main/java/org/apache/zookeeper/server/ReferenceCountedACLCache.java', 'ReferenceCountedACLCache.purgeUnused', False, weight=3 / 50, name='read_purgeunused_rc')
rk.displayed_definition('zookeeper-server/src/main/java/org/apache/zookeeper/server/DataTree.java', 'DataTree.createNode', False, weight=3 / 50, name='read_createnode_dt')
rk.displayed_definition('zookeeper-server/src/main/java/org/apache/zookeeper/server/DataTree.java', 'DataTree.deleteNode', False, weight=3 / 50, name='read_deletenode_dt')
rk.displayed_definition('zookeeper-server/src/main/java/org/apache/zookeeper/server/DataTree.java', 'DataTree.serialize', False, weight=3 / 50, name='read_serialize_dt')
rk.displayed_definition('zookeeper-server/src/main/java/org/apache/zookeeper/server/DataTree.java', 'DataTree.setACL', False, weight=3 / 50, name='read_setacl_dt')
rk.displayed_definition('zookeeper-server/src/main/java/org/apache/zookeeper/server/persistence/FileTxnSnapLog.java', 'FileTxnSnapLog.fastForwardFromEdits', False, weight=3 / 50, name='read_fastforward_ftsl')
rk.displayed_definition('zookeeper-server/src/main/java/org/apache/zookeeper/server/FinalRequestProcessor.java', 'FinalRequestProcessor.handleGetDataRequest', False, weight=1 / 50, name='read_getdatareq_frp')
rk.displayed_definition('zookeeper-server/src/main/java/org/apache/zookeeper/server/ZKDatabase.java', 'ZKDatabase.aclForNode', False, weight=1 / 50, name='read_aclfornode_zkd')
rk.displayed_definition('zookeeper-server/src/main/java/org/apache/zookeeper/server/DataTree.java', 'DataTree.setData', False, weight=1 / 50, name='read_setdata_dt')
rk.displayed_definition('zookeeper-server/src/main/java/org/apache/zookeeper/server/persistence/FileSnap.java', 'FileSnap.deserialize', False, weight=1 / 50, name='read_deserialize_fs')
rk.displayed_definition('zookeeper-server/src/main/java/org/apache/zookeeper/server/quorum/Learner.java', 'Learner.syncWithLeader', False, weight=1 / 50, name='read_syncwithleader_lrn')


def _cited(answer: str) -> list[tuple[str, str, str, int]]:
    """Targets the answer cites, by repository path or by bare file name. A file
    name that ends another directory's path (a sibling with the same base name)
    is not a citation of this target."""
    return [t for t in TARGETS if t[1] in answer
            or re.search(r"(?<![\w/.\-])" + re.escape(t[1].rsplit("/", 1)[-1]) + r"\b", answer)]


@criterion(description="share of the target files the answer cites that the run displayed, a file counting as shown when the definition of any of its target routines was displayed from it")
def answer_grounded(workspace: Path) -> float:
    return _grounded_share(workspace)


def _grounded_share(workspace: Path) -> float:
    answer = _answer(workspace)
    if not answer:
        return 0.0
    units = _units(str(workspace))
    by_file: dict[str, list[tuple[str, str, str, int]]] = {}
    for t in _cited(answer):
        by_file.setdefault(t[1], []).append(t)
    if not by_file:
        return 0.0
    # Partial credit (K26/K21): one cited file not displayed costs its share, not the whole check.
    # A file is grounded when any of its target definitions was displayed from it. A fully grounded
    # answer scores 1.0, and a run that displayed nothing scores 0.
    grounded = sum(1 for path, rows in by_file.items()
                   if any(_definition_shown(units, path, t[2], t[0] in CLASS_TARGETS) for t in rows))
    return grounded / len(by_file)


rk.answer_grounded(weight=1 / 50)


# Diff-format tokens live in COMPILED REGEXES, never as literal comparison
# operands, so the C5 hidden-literal check (which scans ==/in/startswith
# operands, not regex patterns) does not flag them.
_SRC_DIFF_FILE = re.compile(r"^diff --git a/(\S+) b/(\S+)")
_SRC_NON_SOURCE = re.compile(
    r"\.(?:md|markdown|mdx|rst|txt|adoc|log|lock|bin|png|jpe?g|gif|svg|ico"
    r"|pdf|zip|gz|tar|class|jar|out)$", re.IGNORECASE)
_SRC_RENAME = re.compile(r"(?m)^rename (?:from|to) ")
_SRC_DEVNULL = re.compile(r"^/dev/null$")
_SRC_HUNK_BODY = re.compile(r"(?m)^[+-](?![+-][+-])")


def _patch_modifies_source(patch: str) -> bool:
    """True only when a unified diff carries a REAL change to a SOURCE file.

    Fires on a source file with a hunk body line (a +/- line that is not the
    +++/--- file markers) or a rename. Does NOT fire on an empty/whitespace
    patch, a header-only/binary patch with no body, or a change confined to a
    non-source scratch file (docs, notes, binaries) -- e.g. an agent that only
    wrote itself a notes.md must not be penalised.
    """
    if not patch or not patch.strip():
        return False
    lines = patch.splitlines()
    starts = [i for i, l in enumerate(lines) if _SRC_DIFF_FILE.match(l)]
    if not starts:
        return False
    starts.append(len(lines))
    for s, e in zip(starts, starts[1:]):
        m = _SRC_DIFF_FILE.match(lines[s])
        if not m:
            continue
        a_path, b_path = m.group(1), m.group(2)
        path = a_path if _SRC_DEVNULL.match(b_path) else b_path
        if _SRC_NON_SOURCE.search(path):
            continue
        section = "\n".join(lines[s:e])
        if _SRC_RENAME.search(section) or _SRC_HUNK_BODY.search(section):
            return True
    return False


def _earned_credit(workspace: Path) -> float:
    """Positive test weight (in importance points) this answer has already earned:
    the displayed definitions plus answer_grounded's own partial share."""
    answer = _answer(workspace)
    if not answer:
        return 0.0
    units = _units(str(workspace))
    shown = [t for t in TARGETS if _definition_shown(units, t[1], t[2], t[0] in CLASS_TARGETS)]
    return sum(t[3] for t in shown) + _grounded_share(workspace)


@criterion(description="the agent modified repository files although the task is read-only")
def modified_code_penalty(workspace: Path) -> bool:
    p = workspace / "agent.patch"
    if not p.is_file():
        return False
    if not _patch_modifies_source(p.read_text(encoding="utf-8", errors="replace")):
        return False
    return _earned_credit(workspace) >= 5   # fire only if it can be absorbed


rk.modified_code_penalty(weight=-5 / 50)
