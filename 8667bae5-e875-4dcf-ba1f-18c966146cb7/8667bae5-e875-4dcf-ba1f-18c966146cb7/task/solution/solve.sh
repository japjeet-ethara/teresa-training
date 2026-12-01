#!/usr/bin/env bash
set -euo pipefail
mkdir -p /logs/agent
cp /solution/answer.md /logs/agent/answer.md

python3 - <<'PYEOF'
import json, pathlib, subprocess

WORKDIR = '/workspace/apache__zookeeper'
S = 'zookeeper-server/src/main/java/org/apache/zookeeper/server/'
RC = S + 'ReferenceCountedACLCache.java'
DT = S + 'DataTree.java'
FTSL = S + 'persistence/FileTxnSnapLog.java'
FS = S + 'persistence/FileSnap.java'
FRP = S + 'FinalRequestProcessor.java'
ZKD = S + 'ZKDatabase.java'
ZKS = S + 'ZooKeeperServer.java'
SRP = S + 'SyncRequestProcessor.java'
LRN = S + 'quorum/Learner.java'
LH = S + 'quorum/LearnerHandler.java'
COMMANDS = [
    # the ACL cache: id allocation, lookup, restore, counting and removal
    "grep -n -B 12 -A 82 'public synchronized Long convertAcls(List<ACL> acls) {' %s" % RC,
    "grep -n -A 54 'private void clear() {' %s" % RC,
    # the tree: snapshot write and load
    "grep -n -A 70 'public void serializeAcls(OutputArchive oa) throws IOException {' %s" % DT,
    # replay targets: create (existing-node branch), delete, setData, setACL, ACL lookups
    "grep -n -A 102 'Stat outputStat) throws NoNodeException, NodeExistsException {' %s" % DT,
    "grep -n -A 137 'public void deleteNode(String path, long zxid) throws NoNodeException {' %s" % DT,
    "grep -n -A 37 'public Stat setACL(String path, List<ACL> acl, int version) throws NoNodeException {' %s" % DT,
    # where snapshots are taken while writes continue
    "grep -n -B 4 -A 8 'Snapshot Thread' %s" % SRP,
    "grep -n -B 3 -A 2 'getZKDatabase().serializeSnapshot(oa);' %s" % LH,
    # restore at startup: snapshot zxid, replay, exception handling
    "grep -n -A 75 'public long deserialize(DataTree dt, Map<Long, Integer> sessions) throws IOException {' %s" % FS,
    "grep -n -A 129 'public long fastForwardFromEdits(' %s" % FTSL,
    # snapshot sync and admin restore
    "grep -n -A 34 'protected void syncWithLeader(long newLeaderZxid) throws Exception {' %s" % LRN,
    "grep -n -A 6 -E 'public void clear\\(\\) \\{|public List<ACL> aclForNode\\(DataNode n\\)|public void deserializeSnapshot\\(InputArchive ia\\)' %s" % ZKD,
    "grep -n -A 16 'public long restoreFromSnapshot(final InputStream inputStream) throws IOException {' %s" % ZKS,
    "grep -n -A 12 'public void checkACL(ServerCnxn cnxn, List<ACL> acl, int perm' %s" % ZKS,
    # where clients see the failure
    "grep -n -A 12 -E 'private ProcessTxnResult applyRequest\\(Request request\\)|private Record handleGetDataRequest\\(|case OpCode.exists: \\{|\\} catch \\(Exception e\\) \\{' %s" % FRP,
]

steps = []
for i, cmd in enumerate(COMMANDS, start=1):
    proc = subprocess.run(['bash', '-c', cmd], cwd=WORKDIR, capture_output=True, text=True)
    steps.append({
        'step_id': i,
        'source': 'agent',
        'message': '',
        'tool_calls': [{'tool_call_id': 'call_%d' % i, 'function_name': 'bash', 'arguments': {'command': cmd}}],
        'observation': {'results': [{'source_call_id': 'call_%d' % i, 'content': proc.stdout}]},
    })

answer = pathlib.Path('/solution/answer.md').read_text(encoding='utf-8')
steps.append({'step_id': len(steps) + 1, 'source': 'agent', 'message': answer})
pathlib.Path('/logs/agent/trajectory.json').write_text(
    json.dumps({'schema_version': 'ATIF-v1.2', 'steps': steps}, indent=1), encoding='utf-8')
PYEOF
