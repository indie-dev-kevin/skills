# 阶段 QA 复测

并行项目可用 `recheck`。串行项目在 `workflow.json` 设 `qa.recheck: true` 后可用。基线取本阶段最近一次完成的 full QA 的 `full_git_head`。若本阶段标为 `kind: fix`，且每张票的非空 `fixes` 都指向票完工前已入账的问题，可从更早的阶段中最近一次有记录的 full QA 开始，首轮也适用。阶段 `kind` 非法时，`next` 提示跑 full。

已记录本轮所需的 `issue repair` 后，执行 `qa start --phase <P> --environment <env> --artifact-manifest <m> --mode recheck`。按 binding 的 `required_checks` 提交一份独立的 RECHECK 分片。

- **REPLAY（并行）** 在锁内重放所有阶段的 `tests.accept_root` 和 `tests.regression_root`，记录各测试文件的结果。
- **REPLAY（串行）** 原样执行本阶段 `qa_scope.L0` 的构建与单测，再重放本阶段及波及票的 `accept.run`，相同命令只跑一次。配置了 `tests.regression_root` 时重放该目录。
- **IMPACT（两种模式）** 根据 `source_paths` 下改动与票面 touches 的匹配结果，逐条亲自复查波及票的验收。串行复测也纳入 full 启动时记录的未提交和未跟踪源码，即使本轮已还原或删除。旧基线缺这份记录时先跑 full。对本阶段未决 S0/S1 提交 `retests`，并记录仍存在的问题。

用 `workflow.py run` 执行共享环境中的命令。源码改动超出所有票的 touches、阶段不满足条件或缺有效 Git 基线时，跑完整 `full`。本轮以 `qa merge` 的 PASS 或 FAIL 记录阶段状态，交付前仍需完整独立验收。
