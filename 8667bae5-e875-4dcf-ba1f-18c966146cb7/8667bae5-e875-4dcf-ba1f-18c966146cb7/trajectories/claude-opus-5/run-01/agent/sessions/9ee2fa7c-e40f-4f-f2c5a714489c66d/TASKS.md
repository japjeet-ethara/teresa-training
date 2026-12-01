# Task List

1. ✅ Locate ACL cache + snapshot/restore code

2. ✅ Identify first faulty routine (DataTree.createNode line 309)

3. ✅ Validate via faithful simulation; discriminate hypotheses

4. ✅ Trace lifecycle: load, restart, re-sync, setACL, DIFF

5. ✅ Test candidate fixes; find serialization ORDER is root cause
Reordering (tree then ACL table) = 0 failures over 89,287 stress scenarios. Retracted earlier recs 2 and 3(a).
6. ✅ Verify repo unmodified

