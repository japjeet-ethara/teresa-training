# zk-2's lost tenant ACL: create replay over an existing node rewrites the ACL reference without releasing the old one

## 1. Where it originates: the root routine

The defect is in the existing-node branch of `DataTree.createNode` (`zookeeper-server/src/main/java/org/apache/zookeeper/server/DataTree.java`). During transaction replay it interns the transaction's ACL with `aclCache.convertAcls(acl)`, which counts a usage, before the existence check, and then overwrites `existingChild.acl = acls` and throws `NodeExistsException` without releasing the node's previous ACL reference.

Each server keeps its own `ReferenceCountedACLCache`. It maps a numeric ACL id to an ACL list (`longKeyMap`, `aclKeyMap`), keeps a reference count per id (`referenceCounter`), and hands out new ids from the counter `aclIndex`. In `convertAcls`, an unknown ACL gets `incrementIndex()`, which is `++aclIndex`. A `DataNode` stores only the numeric id (`node.acl`). The ids are local to the server's own cache: the same ACL usually has different ids on different servers and across restarts.

Loading a snapshot goes through `DataTree.deserialize`:

1. `aclCache.deserialize(ia)` reads the ACL table that was written into the snapshot. It raises `aclIndex` only to the highest key present in that table (`if (aclIndex < val) aclIndex = val;`).
2. For every node it reads, it calls `aclCache.addUsage(node.acl)`. When the node's id is not in the deserialized table, `addUsage` logs "Ignoring acl ... as it does not exist in the cache" and returns. It neither counts the id nor reserves it: `aclIndex` stays below an id that a live node in the restored tree still holds.
3. It calls `aclCache.purgeUnused()`, which drops table entries that no loaded node counted.

So after the load, `aclIndex` can be lower than ids that loaded nodes still reference. That is the state replay inherits, and replay is supposed to repair it node by node. The repair is where the bookkeeping first goes wrong: `createNode`'s existing-node branch rewrites a node's ACL reference without releasing the one it held, so the cache's counts no longer match the references in the tree. The routines that later throw (`convertLong`) or remove the entry (`removeUsage`) do exactly what they are designed to do with the state they are given.

## 2. Why a loaded node can hold an id that is not in the table

Snapshots are fuzzy.
- `DataTree.serialize` writes `serializeAcls(oa)` (the cache's `serialize`, copied from `longKeyMap`) and only then `serializeNodes(oa)`.
- The snapshot is taken while transactions keep being applied: `SyncRequestProcessor` runs `zks.takeSnapshot()` on a separate "Snapshot Thread", and `LearnerHandler` streams `serializeSnapshot(oa)` of the live leader tree to a learner.
- So an ACL interned after the table was written, by a node created or re-created inside the window, shows up only as an id on a node.
- `FileSnap.deserialize` sets `dt.lastProcessedZxid` to the zxid in the snapshot's name, the zxid at the start, and `FileTxnSnapLog.fastForwardFromEdits` replays every transaction after it.

This is the designed contract: the transactions of the window are replayed on top, and `DataTree.createNode` repairs a node that already exists by giving it the id interned from the transaction's ACL (`existingChild.acl = acls` before `NodeExistsException`).

The table's highest key can also lag the counter for another reason. Ids freed before the snapshot (`removeUsage` deletes the entry when the count reaches zero) leave gaps. The live server keeps counting from its real `aclIndex`, while the restored cache counts from the highest surviving key.

## 3. The chain on zk-2

A minimal sequence of the kind the onboarding job produces. The ids are zk-2's own.

- **Before the snapshot.** Tenant node `t-0390` has ACL P (id 1). A tenant node with ACL G got id 2 and was deleted, which freed id 2. Now `aclIndex` is 2 and the table is {1: P}.
- **Snapshot starts.** The ACL table is written as {1: P}.
- **Inside the window** (applied on the live server, before the nodes are written):
  - a node `/x` is created with ACL O and gets id 3;
  - the config node `t-0417/config` is created with ACL T and gets id 4;
  - `t-0390` is deleted, which frees id 1;
  - `t-0390` is re-created with ACL O and shares id 3.
- **Nodes are written.** The tree has `/x`=3, `config`=4, `t-0390`=3. None of these ids is in the table.
- **Restore.** `deserialize` gives a table of {1: P} and `aclIndex` 1. `addUsage(3)` and `addUsage(4)` are ignored. `purgeUnused` drops id 1. The cache is now empty, with `aclIndex` 1.
- **Replay.**
  1. `create /x (O)` → `convertAcls(O)` interns O as new id 2. `/x` exists, so its id becomes 2.
  2. `create config (T)` → T becomes new id 3, and `config` now has id 3. But `t-0390` still holds its stale id 3, which now means T, another tenant's ACL.
  3. `delete t-0390` → `deleteNode` calls `getACL(node)`, which resolves id 3 to T without error and uses it to filter the delete's watch events. It then calls `aclCache.removeUsage(3)`. T's count drops to zero, and `removeUsage` removes id 3 from all three maps. `config` still points at id 3.
  4. `create t-0390 (O)` → reuses id 2.
- **Result.** zk-2's `config` node references id 3, which no longer exists.

Every read on zk-2 that checks this node's ACL fails:
- the calls are `exists`, `getData` (`handleGetDataRequest`), `getACL` and `getChildren`/`getChildren2` in `FinalRequestProcessor`;
- each calls `zks.checkACL(..., zks.getZKDatabase().aclForNode(n), ...)`, which goes through `ZKDatabase.aclForNode`, then `DataTree.getACL(DataNode)`, then `ReferenceCountedACLCache.convertLong`;
- `convertLong` logs "ERROR: ACL not available for long 3" and throws `RuntimeException("Failed to fetch acls for 3")`;
- `processRequest` catches it in `catch (Exception e)` and answers `Code.MARSHALLINGERROR`. That is the marshalling error the clients see.

Why it is this narrow:
- **Only zk-2.** The other servers built their caches live, with their own ids, and never loaded this snapshot.
- **Only this node.** Only a node whose id was reissued and then freed again is affected. Other nodes were repaired by their own create replay or never held a stale id.
- **Not on a laptop.** It needs ACL churn inside a snapshot window, plus a restart or snapshot sync that loads that snapshot.

Two more details:
- **Wrong ACL in between.** Between steps 2 and 3, `t-0390` resolved to tenant T's ACL on zk-2, and its watch filtering used it. A reissued id silently binds a node to an unrelated ACL before it disappears.
- **Other triggers.** A replayed `setACL` on a stale holder does the same damage. `DataTree.setACL` first calls `removeUsage(n.acl)` on the reissued id, then interns its own ACL.

## 4. Assessing the two diagnoses and the remedy

### The platform team: "the snapshot is fuzzy, so make snapshots consistent"

- **The part that is right.** `DataTree.serialize` really does write the ACL table before the nodes while writes continue, and the restored tree really does reference ids that are missing from the table. Reading `serialize` confirms that.
- **Why it is not the defect.** Fuzziness is the designed contract, not the defect. The design repairs such nodes during replay, through `createNode`'s existing-node branch; the defect is that this repair rewrites the reference without releasing the previous one. Neither the missing id nor the fuzzy write loses the ACL.
- **Why the remedy is not a fix.** Pausing writes while the tree is written:
  - does nothing for snapshots already on disk, which are still loaded by the same code;
  - does nothing for snapshots written by other or older servers;
  - does nothing for snap sync, where `LearnerHandler` serializes the live leader tree for a learner, and that would also need the pause;
  - and it costs write availability on every snapshot.

### The second engineer: "create replay over an existing node rewrites the ACL reference without releasing the old one"

- **This is the defect.** In `DataTree.createNode`, `aclCache.convertAcls(acl)` increments the count before the existence check. The existing-node branch then replaces `existingChild.acl` without `removeUsage` of the previous id. When both ids are equal, it counts the same node twice.
- **It is the first routine to leave the restored bookkeeping wrong.** After this branch runs, the cache's counts no longer match the references held by the tree, and the replayed `deleteNode` / `setACL` that follows operates on that mismatched bookkeeping.
- **Its fix alone is not enough, and can hurt.** If the branch released the previous reference without the reservation, its `removeUsage(previous)` could hit a stale id that has already been reissued to another ACL. That would decrement the wrong entry and could remove it.

### The other rivals

- **`DataTree.deleteNode`, `ReferenceCountedACLCache.removeUsage` and `convertLong`.** They behave as designed: removing an entry whose count reached zero is correct bookkeeping, and refusing an unknown id is correct.
- **`ReferenceCountedACLCache.purgeUnused`.** It correctly drops entries that no loaded node counted.
- **`ReferenceCountedACLCache.addUsage` / `deserialize`.** They leave `aclIndex` below ids the restored tree holds, which is what lets `convertAcls` reissue an id; they are a contributing condition that the correction must also address.

None of the first group is the routine that first leaves the bookkeeping wrong.

## 5. Lifetime of the damaged state

- **Another restart did not help.** The server restores its latest snapshot and replays the log.
  - **If it reloads the same snapshot and log,** replay is deterministic and reproduces the same state.
  - **If it reloads a newer snapshot,** that snapshot carries the damage. `serialize` writes `config`'s id 3, while the table holds only existing keys, so at load `addUsage(3)` is ignored again. No create of `config` follows in the replay to repair it.
- **A later restart can make it worse.** If the reloaded table's highest key is below the dangling id, `aclIndex` starts below it. Once later interning brings the counter to it, a new ACL interned on zk-2 receives id 3, and `config` silently resolves to that unrelated ACL, which may be more permissive. Its use is still not counted, so deleting the other node removes the entry again.
- **Later writes to the node.** `DataTree.setData`, `deleteNode`, and `createNode` for a child (via the parent) call `getACL(...)` eagerly to filter watch events (passed to the watch managers' `triggerWatch`). On zk-2 these throw for the dangling node.
  - **Live,** the exception escapes the apply path (`FinalRequestProcessor.applyRequest` calls `zks.processTxn` outside the response try-block).
  - **During a later restart,** replaying such a write throws out of `DataTree.processTxn` and through `FileTxnSnapLog.processTransaction` / `fastForwardFromEdits`, which catch only `NoNodeException`, so the restore fails and zk-2 cannot start.
  - **The same lookups also abort restores in a different case:** a node deleted and re-created inside the window, whose old incarnation's delete or setData is replayed before the re-create.
- **Re-applying the ACL heals it.** The setACL is prepared on the leader and committed. On zk-2, `DataTree.setACL` calls `removeUsage(3)`, which is ignored because the id is absent, then `convertAcls(acl)`, which binds a valid, counted id.
- **Re-syncing heals it, but only by snapshot.**
  - **A DIFF or TRUNC sync** does not heal it. A DIFF keeps zk-2's own tree. A TRUNC (`ZKDatabase.truncateLog`) calls `clear()` but then `loadDataBase()` rebuilds the tree from zk-2's own snapshot and log, reproducing the same damage.
  - **A SNAP sync** heals it: `Learner.syncWithLeader` calls `ZKDatabase.deserializeSnapshot`, whose `clear()` builds a new `DataTree` (and a new cache with `aclIndex` 0) from the leader's state. Wiping the data directory forces exactly that.
  - **The same code can re-damage it.** That load is itself a fuzzy load through the same code, so the same pattern can recur if ACL churn coincides with it.
- **Other routes into the state:**
  - a learner's or observer's snap sync;
  - the admin restore (`ZooKeeperServer.restoreFromSnapshot`, which calls `deserializeSnapshot(ia, cis)`);
  - any startup through `ZKDatabase.loadDataBase` and `FileTxnSnapLog.restore`.
- **Other readers of the leftover state:**
  - `PrepRequestProcessor.getRecordForPath` (`aclForNode`) if zk-2 leads;
  - the watch-trigger lookups above;
  - the admin server's command authorization (`Commands.handleAuthorization`, which checks a node's ACL);
  - snapshot serialization, which persists the dangling id.

## 6. What a complete correction must change and preserve

1. **In `ReferenceCountedACLCache.addUsage` (restore path).** For a node's id above `aclIndex`, raise `aclIndex` to it, even when the id is absent from the table. Then replay never reissues an id that a loaded node holds. `deserialize`'s key-only advance stays, and the reservation covers the references.
2. **In `DataTree.createNode`'s existing-node branch.** Under the node's lock, release the previous reference with `removeUsage(previousAcl)` after assigning the interned id, including when both ids are equal. This is safe only together with step 1: with reserved ids, a stale previous id is absent, and `removeUsage` ignores it.
3. **Third site, the watch-trigger ACL lookups in `createNode` (parent), `deleteNode` (node and parent) and `setData`.** These must tolerate an id that is absent from the cache. Reservation deliberately leaves stale ids unresolved until their create replays, so with step 1 alone the replayed delete of `t-0390` above would throw in `convertLong` and abort the restore. The tolerant lookup must fail closed: map a missing id to an ACL granting no permissions. It must not map it to `null` or an empty list, because `ZooKeeperServer.checkACL` treats those as unrestricted, so watch events on that node would reach clients without READ permission.

What the correction must preserve:
- the snapshot format;
- server-local ids, with repair taken from the transaction's ACL value rather than the snapshot's number;
- fuzzy snapshots as such, with no pause on writes;
- strict lookups on client paths (`getData`, `getACL`, `setWatches`), so a genuinely missing ACL still fails rather than reading as open.

## Files on the path (under `zookeeper-server/src/main/java/org/apache/zookeeper/server/`)

| File | Routines |
| --- | --- |
| `DataTree.java` | `createNode` (root, existing-node branch); `serialize`, `deserialize`, `deleteNode`, `setData`, `setACL`, `getACL` |
| `ReferenceCountedACLCache.java` | `deserialize`, `addUsage`, `convertAcls`, `convertLong`, `removeUsage`, `purgeUnused` |
| `FileSnap.java` (`persistence`) | `deserialize` |
| `FileTxnSnapLog.java` (`persistence`) | `restore`, `fastForwardFromEdits`, `processTransaction` |
| `ZKDatabase.java` | `aclForNode`, `deserializeSnapshot`, `clear`, `loadDataBase` |
| `FinalRequestProcessor.java` | `processRequest`, `applyRequest`, `handleGetDataRequest` |
| `ZooKeeperServer.java` | `checkACL`, `restoreFromSnapshot` |
| `SyncRequestProcessor.java` | the snapshot thread |
| `Learner.java` (`quorum`) | `syncWithLeader` |
| `LearnerHandler.java` (`quorum`) | the snapshot sent for a SNAP sync |

## Summary for the maintainers

When a server loads a fuzzy snapshot, `ReferenceCountedACLCache.deserialize` sets `aclIndex` only from the serialized ACL table, and `ReferenceCountedACLCache.addUsage`, called by `DataTree.deserialize` for each node, ignores a node's id that is absent from that table without reserving it.

Replay is meant to repair those nodes, but `DataTree.createNode`'s existing-node branch, the root, interns the transaction's ACL and rewrites the node's reference without releasing the previous one. `convertAcls` can reissue an id that a loaded node still holds, and a replayed `deleteNode` or `setACL` of that stale holder then `removeUsage`s the reissued id and removes another node's live ACL. On that server, every ACL-checked read of the surviving node fails in `convertLong` (a marshalling error), and writes to it throw on apply or abort a later restore.

Fuzzy snapshots are by design and are not the cause.

The damage survives restarts and can later rebind the id to an unrelated ACL. It heals only through `setACL` or a SNAP re-sync.

The fix needs three changes: reserve referenced ids in `addUsage`; release the previous reference in `createNode`'s existing-node branch; and give the watch-trigger lookups a non-throwing, fail-closed lookup. The snapshot format and strict client lookups stay as they are.
