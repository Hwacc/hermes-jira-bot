---
name: jira-fix
description: "处理 /fix 与 Bitbucket PR 合入/拒绝反馈——编号修 Bug 建 PR；webhook 合入或 declined 时写 Jira 评论并回复 QQ。触发：/fix、纯编号、bitbucket_pr_fulfilled、bitbucket_pr_rejected"
triggers:
  - "/fix"
  - "jira-fix"
  - "修复bug"
  - "修 bug"
  - "bitbucket_pr_fulfilled"
  - "bitbucket_pr_rejected"
---

# Jira Bug 自动修复（编号 + 逐一执行）

当用户发送以下任一形式时执行本 skill：

- `/fix CG-xxx` / `/fix CG-a CG-b`
- `/fix 1` / `/fix 1 2` / `/fix 1,2`（依赖上一轮 `/jira-analyze` 的编号 session，TTL 30 分钟）
- 用户**只回复** `1` / `1,2` / `1 2`（无其它文字）→ 同等视为 `/fix` 编号
- 末尾可加产品线：`/fix CG-xxx overlay` 或 `/fix 1 overlay`
- **逐一执行，不要批量**：多 KEY 时**逐个**调用脚本（一次一个 KEY），不要一次传多个 KEY（见 Pitfalls #1）
- **指定 Fix Agent（单次，不改默认）**：自然语言或命令末尾带上即可  
  - 「修复 CG-xxx 使用 cursor」「/fix CG-xxx 用 cursor」「/fix 1 cursor」  
  - 「使用 claude」同理  
  - 等价 CLI：`--agent cursor` / `--agent claude`
- **指定 Model（有限别名）**：可与 agent 一起用  
  - Claude：`opus` / `sonnet` / `fable`（如「/fix CG-xxx opus」「使用 sonnet」）  
  - Cursor：`composer` / `grok`（如「/fix CG-xxx grok」；**cursor 默认 grok**）  
  - 模型别名会推断 agent（`grok`→cursor，`opus`→claude）；与显式 `--agent` 冲突则报错  
  - 等价 CLI：`--model opus|sonnet|fable|composer|grok`  
  - 默认也可写在 `repos.json`：`"models": { "claude": "sonnet", "cursor": "grok" }`  
  - 基建回退 claude→cursor 时：**忽略**本次 claude model，改用 `models.cursor`，未配置则 grok
- **Review Gate（可选）**：Fix 合规 + lint/test 后、push 前交叉审查  
  - `repos.json`：`"review": { "enabled": true, "agent": "claude", "model": "opus", "timeout_minutes": 20, "on_infra_fail": "reject" }`（本机可改用 cursor/grok 等）  
  - 未配置或 `enabled: false` → 关；override 可覆盖 project  
  - 单次覆盖：`--review` / `--no-review`，或 NL「需要审查」「跳过审查」  
  - Review 上下文：Summary + Description（截断同 Fix）+ **image 附件** + diff；只审不改  
  - 若 Review 输出是散文而非 JSON：在启发式判定出明确单向 PASS/FAIL 后再跑 **结构化抽取**（只读散文→JSON；不重审代码）；抽取结果不得翻转启发式 verdict；抽取失败则回退启发式短摘要 
  - PASS → push/PR；FAIL 或不通过的 infra（默认 reject）→ 不建 PR

**不要**把 Hermes 分析出的根因/建议喂给 Fix Agent；脚本只读 Jira 原始字段。  
例外：
- 评论中有本 bot 写入的最新 **PR Declined** 记录 → 拒绝原因注入 Fix Agent prompt（指导重修）。
- 评论中有本 bot 写入的最新 **`[Hermes Review Fail]`** 块（Review Gate FAIL）→ summary/reasons/suggestions/risks 注入 Fix Agent prompt，作为下次修复的 reference。若其后已有成功修复 / PR 合入评论，则**不再注入**（视为已过期）。

## 前置条件

| 变量 | 说明 |
|------|------|
| `JIRA_USER_EMAIL` / `JIRA_API_TOKEN` / `JIRA_CLOUD_ID` | 读票 + 评论 |
| `BITBUCKET_USERNAME` / `BITBUCKET_APP_PASSWORD` | Bitbucket 建 PR |
| 本机仓库根目录 `config/repos.json` | 从 template 复制 |
| `claude` CLI | 默认 Agent；基建失败回退 Cursor。编排层用 `--strict-mcp-config` + `--disallowedTools mcp__*` + `--append-system-prompt` **禁用 MCP**（含 Atlassian/Jira）。若模型仍无视 Summary 索要票详情：自动强化 prompt 重试一次，再失败则回退 Cursor |
| `repos.json` `monorepo_package` | 可选，相对 git 根的子包路径（如 `packages/overlay`）。命中后 Fix/Review prompt 聚焦该包；worktree/PR 仍在仓库根。缺省=整仓 |
| `agent` / Cursor Agent CLI | 用户指定 `cursor` 时需要 |

## 交互（必须遵守）

若用户指定了 Agent / Model / Review 开关，**两步命令都必须带上**相同参数（或把 `cursor`/`claude`/`opus`/`grok`/`需要审查`/`跳过审查` 等作为 targets token，脚本会识别）。

1. **先**用脚本解析目标（不跑修复），立刻回复用户「已开始」：

```
python "{skillDir}/scripts/jira_fix.py" <targets...> [--agent cursor|claude] [--model opus|sonnet|fable|composer|grok] [--review|--no-review] --resolve-only
```

把 JSON 里的 `message_qq` 发给用户（例如 `🔧 已开始修复 CG-20926（agent=cursor）（model=grok）（review=on）…`）。

2. **再**跑全流程。**多 KEY 时必须逐一跑**（一次传一个 KEY），等上一个完成后再跑下一个：

```bash
python "{skillDir}/scripts/jira_fix.py" CG-20926            # 先跑第一个
python "{skillDir}/scripts/jira_fix.py" CG-20927            # 完成后再跑下一个
```

不要一次传多个 KEY（`jira_fix.py 1 2 3`）——脚本内串行在长时间运行中容易卡死（见 Pitfalls #1）。

示例：

```
python "{skillDir}/scripts/jira_fix.py" CG-20926
python "{skillDir}/scripts/jira_fix.py" CG-20926 --agent cursor
python "{skillDir}/scripts/jira_fix.py" CG-20926 --model grok
python "{skillDir}/scripts/jira_fix.py" CG-20926 --no-review
python "{skillDir}/scripts/jira_fix.py" CG-20926 需要审查
python "{skillDir}/scripts/jira_fix.py" CG-20926 使用cursor
python "{skillDir}/scripts/jira_fix.py" CG-20926 opus
python "{skillDir}/scripts/jira_fix.py" CG-20926 使用sonnet
python "{skillDir}/scripts/jira_fix.py" 1 2
python "{skillDir}/scripts/jira_fix.py" 1,2 overlay
python "{skillDir}/scripts/jira_fix.py" CG-20926 --dry-run
```

3. 结束后用最终 JSON 的 `message_qq` 回复用户。  
   - 单票：成功/失败一条  
   - 批量：含 `汇总: x/y 成功` 与每票结果  

4. 编号过期或不存在：把脚本 `error` / `message_qq` 原样告知，提示重新 `/jira-analyze` 或改用 KEY。不要自行猜编号。

## 会话文件

由 `jira-analyze` 自动写入 `$HERMES_HOME/jira-fix-sessions/default.json`。  
调试：`python "{skillDir}/scripts/fix_session.py" show`

## 脚本职责（单票循环）

worktree `fix/<KEY>` → 下载 Jira 附件到 `.jira-fix-attachments/`（不入 commit）→ Fix agent → 校验 commit（无 commit 时编排层可兜底；有 commit 但 message 缺 KEY 时自动 amend tip）→ 可选 lint/test → **Review Gate**（若开启）→ PASS 后 push → PR → Jira 评论。  
失败时 JSON 含 `agent_log` / `review.review_log`（含完整 prompt）。Review FAIL 或 infra reject 时**不 push、不建 PR**；FAIL 时 Jira 评论含短摘要 + `[Hermes Review Fail]` 机器块，供下次 `/fix` 回灌。

**Bitbucket PR 韧性：** 建 PR 前先查是否已有 `OPEN` 同源分支 PR（幂等）；超时/断连/5xx 指数退避重试（默认 3 次）。若 **push 已成功** 但 PR 仍失败：`ok=false` + `partial=true` + `pushed=true`，Jira/QQ 发 ⚠️（含分支名与错误），**不要**当成整票修复失败而丢掉远端分支。

## 失败时

不要手动换 Agent 重试（脚本已处理基建回退）。直接转发 `message_qq`。  
若见「已 push，PR 失败」：告知用户分支已在远端，可手动建 PR 或稍后重跑 `/fix`（会复用已有 OPEN PR）。

## Pitfalls（2026-08 实战记录）

1. **批量跑会卡死**：一次传多个 KEY（如 `jira_fix.py 1 2 3 4`）在长时间串行中会卡住（python 进程无子进程、无网络活动、CPU 不动，但也不退出；Claude 已完成但 push/PR 阶段挂起）。**多票必须逐一跑**，每票完成后确认 ok 再跑下一票。
2. **worktree/分支残留冲突**：上一次失败（或中断）会留下 `fix/<KEY>` 分支和 worktree，重跑时报 `a branch named 'fix/<KEY>' already exists`。清理方法：
   ```bash
   cd <repo> && git worktree remove <wt路径> --force
   git branch -D fix/<KEY> && git worktree prune
   ```
   （worktree 在 `Temp/jira-fix-wt-*/` 下，用 `git worktree list` 找。）
3. **中断后丢失修复成果**：批量脚本被 kill 后，已完成的 worktree 会被清理、远端无分支，Claude 的 commit 丢失。若 agent 日志（`Temp/jira-fix-agent-logs/<KEY>-*.log`）显示 `subtype: success` 且 worktree 仍在 → 手动 `git push` + 建 PR + Jira 评论接管收尾。
4. **repos.json 双副本陷阱（本机 Windows 实测 2026-09）**：机器上存在两份 repos.json——仓库版 `C:\my-workspace\hermes-jira-bot\config\repos.json`（gitignore，用户日常编辑）与运行时版 `%HERMES_HOME%\config\repos.json`。Hermes 执行 AppData skill 副本时 `find_repos_path()` 的 `parents[3]` = hermes 主目录 → **命中 HERMES_HOME\config\repos.json，不是仓库版**；只改仓库版不会生效（事故：旧快照 review=true 覆盖新配置，表现为 /fix 行为与 repos.json 不符）。**已用 hardlink 统一**（原生 symlink 需管理员/开发者模式，无权限回退 hardlink）：
   ```bash
   APP='C:\Users\chuancheng.hua\AppData\Local\hermes\config\repos.json'
   REPO='C:\my-workspace\hermes-jira-bot\config\repos.json'
   rm -f "$APP" && ln "$REPO" "$APP"   # 断链后重跑即可
   ```
   验证：`python -c "import os;print(os.path.samefile(r'C:\Users\chuancheng.hua\AppData\Local\hermes\config\repos.json', r'C:\my-workspace\hermes-jira-bot\config\repos.json'))"` → True。统一后 repos.json **无缓存、每次运行重新读盘** → 只编辑仓库版，下次 /fix 实时生效。⚠️ hardlink 在编辑器「temp+rename」保存或 git 整文件替换时静默断链，断后重跑 `ln`；想更稳可开 Windows 开发者模式换 symlink。
5. **`default.monorepo_package` 会继承污染 version_lines 票（2026-09 CG-21066 事故）**：repos_resolve 里 `base = _merge(project_defaults, default)`，无 override 票命中 `version_lines`（如 11.x → cortex10-frontend 传统仓库，无 packages/ 目录）后仍保留 base 的 `monorepo_package: packages/desktop` → 脚本建 worktree 后找不到该目录直接失败（agent 未启动、无 push）。**`monorepo_package` 只能放精确位置**：`versions."12.0"` 精确版本条目（12.x monorepo）或 product override（overlay 自带），**不要放 `CG.default`**。修复：从 default 移除该字段；version_lines 票恢复全仓修复。诊断方法：`python skills/jira-fix/scripts/repos_resolve.py CG --version "V11.12 Public Release"` 看 `monorepo_package` 是否应为 null。
6. **declined 中文反馈歧义 → 先人工确认方向，勿盲目重跑 agent（2026-09 CG-21066 实测）**：declined reason「不显示灰底是指`不要显示灰底`」是同义反复句式，sonnet 首次 + opus 注入 reason 重修**两次都跑反方向**（都理解成"补灰底"，实际 reviewer 要"移除/覆盖灰底"），opus 一次白烧 $3.65。**规则**：declined reason 语义含糊/同义反复时，先向用户给出 A/B 方向确认（如「加样式 vs 移除样式」），确认后再动手；CSS 类简单改动直接**手动精准修复**（读 SCSS 找 specificity 泄漏点，比 agent 便宜可靠），不必重跑 agent。**Bitbucket Cloud 无 reopen declined PR 端点**（`POST /pullrequests/{id}/reopen` → Resource not found）→ force push 同分支后需**新建 PR**（同源分支可重复建）。

## Bitbucket PR 合入 / 拒绝（webhook → Hermes）

由薄适配层转发（**不是**适配层写 Jira）。按 `event_type` 执行：

### `bitbucket_pr_fulfilled`（合入）

```
python "{skillDir}/scripts/pr_lifecycle.py" fulfilled {key} --pr-url "{pr_url}" --pr-id "{pr_id}" --branch "{branch}" --base "{base}" --repo "{repository}" --actor "{merged_by}"
```

用中文简短回复（可参考 `message_qq`）。不要再改代码、不要再开 PR。

### `bitbucket_pr_rejected`（Declined）

```
python "{skillDir}/scripts/pr_lifecycle.py" rejected {key} --pr-url "{pr_url}" --pr-id "{pr_id}" --branch "{branch}" --base "{base}" --repo "{repository}" --actor "{declined_by}" --reason "{reason}"
```

**必须**在 Jira 评论与 QQ 回复中带上 `reason`（若非空）。可参考 `message_qq`。不要自动重修，除非用户明确要求。
