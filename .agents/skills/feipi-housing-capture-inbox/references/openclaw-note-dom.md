# OpenClaw 小红书页面取证

仅在匿名提取受限后加载。先 open about:blank，再用 Housing 入口 `navigate --record 记录ID --target-id 返回的targetId` 导航完整原链接一次。它直接从记录传递 URL，避免使用工具输出中已脱敏的访问参数；沿用标准 OpenClaw 浏览器检查。导航等待 load 超时不代表详情没加载；对同一 targetId 做一次定向 snapshot，详情已出现时可继续。普通推荐登录弹窗可正常关闭；验证码或实际登录限制保留状态，不处理。

对同一 targetId 调用当前 Housing 入口：

```bash
python3 "$SKILL_DIR/scripts/housing_tool.py" --repo-root "$HOME/Documents/life/2028.装修/home-renovation-playbook-2028" \
  capture-page --record 记录ID --target-id 返回的targetId --output-file /本次新任务目录/rendered-note.json
```

命令从已安装的 `feipi-xiaohongshu-read-note` 读取其 `scripts/xiaohongshu_visible_note.js`，通过标准 OpenClaw 浏览器 evaluate 执行，然后将返回对象直接写入文件并核对收件身份。回执提供文件路径、笔记 ID 和图片数。安装根不同可传 `--skills-root`，它指向包含各 Skill 目录的父目录。

核对笔记 ID 和可见详情时，读取已安装的 `feipi-xiaohongshu-read-note` 中 `references/rendered-note.md`。其中维护可见 DOM、原图轮播和视频流的取证规则。

调用 Housing 入口 `extract --record 记录ID --output-dir 新输出目录 --rendered-note rendered-note.json`。通用提取器收到记录中的完整原链接和浏览器取证文件。随后按主流程读图、登记观察并补回原记录。
