# OpenClaw Telegram 收件入口

## 当前交互

继续使用原来的 Telegram 机器人私聊：

- `/housing <装修|住宅|置换|学区|小区|房源> <原话> [URL]`
- `/housing 查找 <关键词，以空格分隔>`
- `/housing 重新提取 <记录ID>`
- `/housing 复核 [YYYY-MM]`

私聊中的链接命令先保存原话并回执，再由后台提取和总结。机器人在同一私聊发送摘要和带说明的配图。手机上直接回复摘要或某张图，用语音或文字提修改。回复图片时，“这张”指被回复的图片。只提建议会收到新版预览，回复「可以提交」才同步。也可以在一条意见末尾说「改完直接提交」，全部意见处理完并通过校验后自动提交。提交回执以私有 NAS Git 的实际结果为准。

回复旧版时会收到当前预览。桌面端可用 `/housing 预览 <记录ID>` 重看，并用 `/housing 确认 <预览码>` 提交该版。

## 调度与 Skill 边界

- **OpenClaw 入口插件**识别账号和发送者，记录每条预览消息的 Telegram ID，关联回复到该版草稿或具体图片。沿用 OpenClaw 语音预处理、转写及模型调度，将修订、发送、私有 NAS 发布和回执串起来。模型调用只生成计划，无工具权限。
- **装修 Skill**在 `.local/housing/mobile-review/` 保存单条记录的可修改草稿和修订依据。它按字面核查当前版本、摘要改动和保留画面，生成预览并锁定待发布版本。提交授权来自本轮原始回复或语音转写，经过确定性校验。原始取证和未采用图片留作本地历史。

不需要创建群或 Topic。`/` 是 Telegram Bot 命令前缀；命令菜单由 OpenClaw 向 Telegram 注册，`feipi-housing-inbox` 插件在模型调用前执行收件和回执。

## OpenClaw 配置合同

本机 OpenClaw 配置需要同时满足以下各项：

1. 在 feipi-openclaw 的 `skill-list/` 声明本 skill 和 Agent Kit 的 `feipi-video-read-url`、`feipi-xiaohongshu-read-note` 来源，由 `make bootstrap` 安装到 `~/.openclaw/skills`。不直接挂载源码为 live skill。
2. `channels.telegram.customCommands` 注册 `housing` 与既有 `growth`。该字段只生成菜单，不实现落盘行为；复核、查找、重试都是 housing 参数，不新增命令菜单。
3. `channels.telegram.direct["<telegram-user-id>"].systemPrompt` 将 `/housing` 路由到 `$feipi-housing-capture-inbox`，要求链接收件自动继续提取，并禁止写正式目录和执行 Git 提交。

4. 启用插件 `feipi-housing-inbox`，从住宅收件技能的 `scripts/openclaw-plugin` 加载，只接收配置中的授权私聊。任务状态存于资料库忽略的 `.local/housing/telegram-queue/`，Gateway 重启后继续读取队列。

示意配置：

```json
{
  "channels": {
    "telegram": {
      "customCommands": [
        {"command": "housing", "description": "记录、提取或查找住宅装修信息"}
      ],
      "direct": {
        "<telegram-user-id>": {
          "systemPrompt": "将 /housing 路由到 $feipi-housing-capture-inbox；先分流查找和重试，链接收件先保存再自动提取图文/视频证据并更新摘要关键词，不下载完整原视频。"
        }
      }
    }
  }
}
```

## 验证顺序

1. `openclaw config validate --json`：配置合法。
2. `openclaw skills list --json`：上述三个技能均为 `eligible=true`、`modelVisible=true`。
3. 重启 Gateway：让 Telegram 菜单重新注册。
4. `openclaw channels status --channel telegram --probe --json`：通道为 `running=true` 且 `probe.ok=true`。
5. 从 Telegram 客户端发送一条 `/housing`，确认机器人回执的相对路径与 `00-Inbox/YYYY-MM/` 中的文件一致。
6. 实际发送 B站视频、小红书图文或视频链接，确认正文、字幕/ASR、图片/关键帧的实际完成状态；仅匿名页面外壳、登录限制或帧未读不能算内容提取通过。
7. 用来源原文中出现但摘要未保留的词执行 `/housing 查找`；再次发送同一链接和重试失败，确认主记录、关键词及已有成功内容保持完整。

自动收件写 `00-Inbox`，候选附件放在本地并由 Git 忽略。整理后的笔记在预览完整发送且收到提交授权后进入 `.local/nas-sync/`。发布器用独立 Git 索引推到 `nas-backup/main`。超过 10 MiB 的附件和视频只上传 NAS 大文件共享，Git 留恢复清单。暂时无法连接 NAS 或遇到远端笔记冲突时保留待处理任务。详细路径和恢复命令见 [storage.md](../storage.md)。

若菜单里能看到命令但没有落盘，优先检查技能发现和私聊 `systemPrompt`；`customCommands` 本身不会执行脚本。
