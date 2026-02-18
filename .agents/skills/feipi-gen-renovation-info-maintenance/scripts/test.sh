#!/usr/bin/env bash
set -euo pipefail

skill_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
tool="$skill_dir/scripts/inbox_tool.sh"

tmp_dir="$(mktemp -d)"
trap 'rm -rf "$tmp_dir"' EXIT

mkdir -p "$tmp_dir/00-Inbox"

# 1) 正常场景：创建视频收件条目
"$tool" upsert-video \
  --repo-root "$tmp_dir" \
  --date "2026-02-19" \
  --title "机柜DIY教程（测试）" \
  --url "https://www.bilibili.com/video/BV1zfsmzyEu8/" \
  --author "我是镇海" \
  --category "弱电机柜" \
  --system "弱电" \
  --room "全屋" \
  --keywords "弱电,机柜,DIY" \
  --summary "机柜DIY教程，附清单。" \
  --comment "三层别墅方案，可简化。" \
  --fit-note "140平可简化。" > "$tmp_dir/create.out"

grep -q '^mode=created$' "$tmp_dir/create.out"

target_file="$(find "$tmp_dir/00-Inbox/2026-02" -type f | head -n 1)"
[[ -n "$target_file" ]]
grep -q '分类: "弱电机柜"' "$target_file"
grep -q '系统: "弱电"' "$target_file"
grep -q '主题: "机柜DIY教程（测试）"' "$target_file"

# 2) 边界场景：同 URL 更新，不新增文件
"$tool" upsert-video \
  --repo-root "$tmp_dir" \
  --date "2026-02-19" \
  --title "机柜DIY教程（测试）" \
  --url "https://www.bilibili.com/video/BV1zfsmzyEu8/" \
  --author "我是镇海" \
  --category "弱电机柜" \
  --system "弱电" \
  --room "全屋" \
  --keywords "弱电,机柜,DIY" \
  --summary "机柜DIY教程，附清单。" \
  --comment "更新后的点评" \
  --fit-note "更新后的适配判断" > "$tmp_dir/update.out"

grep -q '^mode=updated$' "$tmp_dir/update.out"
file_count="$(find "$tmp_dir/00-Inbox/2026-02" -type f | wc -l | tr -d ' ')"
[[ "$file_count" == "1" ]]
grep -q '更新后的点评' "$target_file"

# 3) 联想场景：先新增第二条，再检索关联
"$tool" upsert-video \
  --repo-root "$tmp_dir" \
  --date "2026-02-20" \
  --title "弱电布线与机柜整理" \
  --url "https://example.com/video2" \
  --author "测试作者" \
  --category "弱电机柜" \
  --system "弱电" \
  --room "全屋" \
  --keywords "弱电,机柜,布线" \
  --summary "另一个弱电机柜视频。" \
  --comment "关注简化方案。" \
  --fit-note "偏向轻量化。" > /dev/null

"$tool" related \
  --repo-root "$tmp_dir" \
  --category "弱电机柜" \
  --system "弱电" \
  --keywords "弱电,机柜" > "$tmp_dir/related.out"

grep -q '^## 关联收件箱$' "$tmp_dir/related.out"
grep -q '^## 需求调整候选$' "$tmp_dir/related.out"
grep -q '^## 方案修改候选$' "$tmp_dir/related.out"

# 4) 异常场景：缺少 URL，必须失败
if "$tool" upsert-video \
  --repo-root "$tmp_dir" \
  --date "2026-02-20" \
  --title "缺少URL测试" \
  --category "弱电机柜" \
  --system "弱电" >/dev/null 2>&1; then
  echo "失败：缺少 URL 时不应成功" >&2
  exit 1
fi

echo "测试通过: $skill_dir"
