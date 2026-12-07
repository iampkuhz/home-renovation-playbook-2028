# Git 与附件绑定

项目 ID 为 `home-renovation`。NAS 绑定由运行环境中的本地 `storage.json` 声明。

## 保存边界

Git 保存需要审阅和追溯的小型源码、配置、笔记；密钥与认证状态不入库。新加入 Git 的单个文件上限为 10 MiB，超过时改为附件；这是提交检查要求，不是 `.gitignore` 的按大小自动过滤。已跟踪文件不会因新增忽略规则自动移出。

40-Assets/ 下的说明文字仍可进 Git；PDF、音视频等原附件在 NAS 保留相同相对路径。

| 附件组 | 选择范围 | 保存策略 | 说明 |
|---|---|---|---|
| original-assets | `40-Assets/**` | 保留 | 附件中的 Markdown 若已在 Git 则排除；仅同步被忽略的原始文件。 |
| inbox-attachments | `00-Inbox/**` | 保留 | 只选择 Git 未跟踪且被忽略的原始附件。 |

选择范围中的通配符按仓库相对路径理解；通用二进制后缀在各级目录生效。多个附件组重叠时以先匹配的组为准。仅处理声明范围内、被 Git 忽略且未被 Git 跟踪的文件；不能遍历复制全部被忽略内容，更不能复制 `.git`、凭据或依赖目录。

## Telegram 收件版本同步

`storage.json` 的 `git_policy.housing_nas_sync` 声明私有 Gitea 和 `main` 分支。整理后的笔记先在 Telegram 发回摘要和带说明的图片。手机上直接回复摘要或图片。只提修改意见时先发回新版，收到「可以提交」或已完成「改完直接提交」这一明确指示后，才按对应版本建立快照。桌面端可使用 `/housing 确认 <预览码>`。仅当回复属于同一私聊、预览完整送达且版本匹配时才能发布。原始收件而尚无摘要时，沿用文本自动同步。

经确认且单文件不超过 **10 MiB** 的配图随本条 Markdown 进入 Git。超过上限的附件和所有视频走 NAS 大文件共享，Git 只保存路径、大小、SHA-256 清单与相应链接。自动流程只迁移本次确认清单里的媒体。ZIP 和原始提取文件留在本机。

暂无法连通 NAS 时，已保存的任务会留在 `.local/nas-sync/pending/`。每笔的结果位于 `.local/nas-sync/events/`。发布使用独立的裸 Git 仓库和临时索引；重复内容不创建新提交，远端独立修改了同一条笔记时停止覆盖并保留任务。

## NAS 如何绑定

为每个项目固定一个命名空间：

```text
<NAS 大文件共享挂载根>/projects/home-renovation/<仓库内相对路径>
```

`storage.json` 当前绑定到 `/Volumes/large-files`。换机后按实际挂载路径调整 `storage_binding.nas_root`。同步脚本要求该目录是已挂载的文件系统。

## 大附件同步命令

在仓库根目录运行。自动发布生成的 `nas-media.json` 可直接用于拉取。手动归档视频时，先把已选视频留在对应的 `40-Assets` 子目录，再生成清单并上传。

```bash
media_tool=.agents/skills/feipi-housing-capture-inbox/scripts/nas_media.py
manifest="40-Assets/笔记目录/nas-media.json"
python3 "$media_tool" --repo-root . manifest --manifest "$manifest" --file "40-Assets/笔记目录/原视频.mp4"
python3 "$media_tool" --repo-root . push --manifest "$manifest"
```

上传并核验成功后，只将清单和引用它的笔记加入 Git。

在另一台机器取得 Git 中的清单后，挂载共享，再恢复到原相对路径：

```bash
python3 .agents/skills/feipi-housing-capture-inbox/scripts/nas_media.py --repo-root . pull \
  --manifest "40-Assets/笔记目录/nas-media.json"
```

脚本逐一核对文件大小和 SHA-256。已有同内容则跳过，已有不同内容则停止。只复制清单明确列出的文件。

## 新 Mac 恢复

1. 克隆对应 Git 仓库，并从自己的运行环境取得 `storage.json`。
2. 挂载已确认的 NAS 共享，按项目 ID 找到附件。
3. 按原相对路径恢复所需文件，并校验 SHA-256。恢复时跳过 Git 已跟踪文件，冲突停止，不覆盖。
4. 抽查现有 Markdown/业务记录链接。未恢复附件明确记为缺失，不能当作文件不存在。

Git 工作区不交给 Drive 双向同步。若以后采用 Drive 自动同步，仅同步独立的附件目录；当前混放了 Git 笔记与附件的目录，不能整目录交给 Drive。
