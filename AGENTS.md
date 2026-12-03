# 本仓规矩（写给所有在这个仓里干活的 agent）

## 提交与身份

- 提交身份：`L4ST-afk <336877330+L4ST-afk@users.noreply.github.com>`；`git config` 与门面版权行一致。
- ⛔ 不自行提交、不推送、不合并：实现在临时 worktree 里跑到 `ready_to_commit` 就停，等人签字。
- ⛔ 不加 `Co-authored-by:` 尾注，⛔ 用工具身份或占位名提交。

## 先读什么

- `SKILL.md`：章程与主链（建 worktree → 实现 → 构建测试 → 双评审 → 停 `ready_to_commit`）。
- `references/`：判据索引与逐卷说明；`judgments/`：一条判据一个文件。
- `安装说明.md`：装法与依赖；`pr-policy.json`：允许改的前缀与人签前缀。

## 改完跑什么

- `python3 scripts/selftest.py`：离线全量自检；改引擎、改闸、改判据后必须跑。
- `python3 scripts/gen_index.py --check`：判据索引由脚本单向生成，⛔ 手改 `references/judgments.md`。
- 已知红只认 `scripts/selftest-baseline.txt` 里登记过的条目；没登记的一律当场修。

## 边界

- 保护路径与人签前缀见 `pr-policy.json`；改门槛本身只走人签。
- 路径一律从 `Path(__file__)` 现推，⛔ 写死 `/Users/…` 或家目录。
- 公开面⛔ 内部件名、个人绝对路径、厂商端点与凭据默认值；推送前过外发体检。
- `README.md` / `README.en.md`、`CHANGELOG.md` 中英同改；封面固定 `docs/cover.jpg`。
- beta 与已知缺陷照实写，⛔ 说成稳定版。
