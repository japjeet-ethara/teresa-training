# Prepares the repository the agent reads. The fetch stage shallow-fetches only
# the pinned commit by SHA (a full clone is avoided), drops build tooling,
# examples, system-test harnesses and prose docs the analysis does not need,
# strips comments and docstrings line-count-preservingly together with every
# test tree, deletes the sanitiser in the same layer, then wipes and
# re-initialises history so no pack file can hand the original text back.
# Only the cleaned tree reaches runtime.
FROM python:3.12-bookworm@sha256:5560e9ab8709f459489e5b8aa696eda8a07ef821e14bb122be62d91234bfa98b AS fetch
COPY sanitize.py /opt/hg/sanitize.py
RUN git init -q /src/apache__zookeeper \
 && cd /src/apache__zookeeper \
 && git remote add origin https://github.com/apache/zookeeper.git \
 && git fetch --depth 1 origin 5cc6962c14b7d2069138a01a90edea7eb39634aa \
 && git checkout -q FETCH_HEAD \
 && rm -rf .github dev tools zookeeper-website zookeeper-it zookeeper-compatibility-tests zookeeper-assembly zookeeper-contrib zookeeper-specifications zk-merge-pr.py Jenkinsfile Jenkinsfile-owasp Jenkinsfile-PreCommit Jenkinsfile-s390x \
 && find . -name '*.md' -not -path './.git/*' -delete \
 && python3 /opt/hg/sanitize.py /src/apache__zookeeper --languages java --strip-tests \
 && find . -type d \( -path '*/src/test' -o -path '*/src/testFixtures' -o -path '*/src/integrationTest' \) -prune -exec rm -rf {} + \
 && rm -rf /opt/hg \
 && rm -rf .git \
 && git init -q -b base . \
 && git -c user.email=harbor@local -c user.name=harbor add -A \
 && git -c user.email=harbor@local -c user.name=harbor commit -q -m base

FROM python:3.12-bookworm@sha256:5560e9ab8709f459489e5b8aa696eda8a07ef821e14bb122be62d91234bfa98b AS runtime
# The agent runs as uid 1000 and owns only /logs/agent; the repository stays
# root-owned, so every file is readable and none is writable.
RUN groupadd --gid 1000 agent \
 && useradd --uid 1000 --gid 1000 --create-home --shell /bin/bash agent \
 && mkdir -p /logs/agent /logs/verifier /logs/artifacts /workspace \
 && chown 1000:1000 /logs/agent \
 && git config --system --add safe.directory '*'
COPY --from=fetch /src/apache__zookeeper /workspace/apache__zookeeper
WORKDIR /workspace/apache__zookeeper
USER 1000:1000
