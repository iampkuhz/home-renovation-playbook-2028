#!/usr/bin/env bash
set -euo pipefail

skill_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
tool="$skill_dir/scripts/inbox_tool.py"
tmp_dir="$(mktemp -d)"
repo_root="$tmp_dir/repo"
trap 'rm -rf "$tmp_dir"' EXIT
mkdir -p "$repo_root/00-Inbox"

json_value() {
  python3 -c 'import json,sys; print(json.load(open(sys.argv[1], encoding="utf-8"))[sys.argv[2]])' "$1" "$2"
}

# 1) 文本收件与机器回执
python3 "$tool" --repo-root "$repo_root" capture \
  --domain "装修" --date "2026-08-30" \
  --text "弱电箱需要预留独立散热空间 #弱电" > "$tmp_dir/text.json"
[[ "$(json_value "$tmp_dir/text.json" mode)" == "created" ]]
[[ "$(json_value "$tmp_dir/text.json" processing_status)" == "已记录" ]]
[[ "$(json_value "$tmp_dir/text.json" suggested_destination)" == "20-Renovation/22-Requirements" ]]
[[ "$(json_value "$tmp_dir/text.json" git_committed)" == "False" ]]
text_file="$repo_root/$(json_value "$tmp_dir/text.json" relative_file)"
grep -q '^领域: "装修"$' "$text_file"
grep -q '^信息类型: "需求"$' "$text_file"

# 2) 完全相同的文本不重复写入
python3 "$tool" --repo-root "$repo_root" capture \
  --domain "装修" --date "2026-08-30" \
  --text "弱电箱需要预留独立散热空间 #弱电" > "$tmp_dir/text-repeat.json"
[[ "$(json_value "$tmp_dir/text-repeat.json" mode)" == "unchanged" ]]
[[ "$(find "$repo_root/00-Inbox/2026-08" -type f | wc -l | tr -d ' ')" == "1" ]]

# 3) 视频链接无法提取时先以待提取状态落盘
python3 "$tool" --repo-root "$repo_root" capture \
  --domain "装修" --date "2026-08-30" \
  --text "先记录这个弱电布线视频" \
  --url "https://www.bilibili.com/video/BV1TEST/?spm_id_from=333.337" > "$tmp_dir/video.json"
[[ "$(json_value "$tmp_dir/video.json" information_type)" == "视频" ]]
[[ "$(json_value "$tmp_dir/video.json" processing_status)" == "待提取" ]]
video_file="$repo_root/$(json_value "$tmp_dir/video.json" relative_file)"
grep -q '链接: "https://www.bilibili.com/video/BV1TEST"' "$video_file"

# 4) 同一 URL 的新点评更新原文件，跟踪参数不影响去重
python3 "$tool" --repo-root "$repo_root" capture \
  --domain "装修" --date "2026-08-31" \
  --text "补充关注视频里的散热做法" \
  --url "https://www.bilibili.com/video/BV1TEST/" > "$tmp_dir/video-update.json"
[[ "$(json_value "$tmp_dir/video-update.json" mode)" == "updated" ]]
[[ "$(find "$repo_root/00-Inbox/2026-08" -type f | wc -l | tr -d ' ')" == "2" ]]
grep -q '先记录这个弱电布线视频' "$video_file"
grep -q '补充关注视频里的散热做法' "$video_file"

# 5) 学区、小区和房源分别路由
python3 "$tool" --repo-root "$repo_root" capture \
  --domain "学区" --date "2026-08-30" --text "待核验当年划片" \
  --url "https://example.com/school" > "$tmp_dir/school.json"
python3 "$tool" --repo-root "$repo_root" capture \
  --domain "小区" --date "2026-08-30" --text "记录小区物业资料" \
  --url "https://example.com/community" > "$tmp_dir/community.json"
python3 "$tool" --repo-root "$repo_root" capture \
  --domain "房源" --date "2026-08-30" --text "记录匿名房源线索" \
  --url "https://example.com/property" > "$tmp_dir/property.json"
[[ "$(json_value "$tmp_dir/school.json" suggested_destination)" == "30-Knowledge/Housing/School-Districts" ]]
[[ "$(json_value "$tmp_dir/community.json" suggested_destination)" == "30-Knowledge/Housing/Communities" ]]
[[ "$(json_value "$tmp_dir/property.json" suggested_destination)" == "30-Knowledge/Housing/Properties" ]]

# 6) 月度复核只读
find "$repo_root/00-Inbox" -type f -print0 | sort -z | xargs -0 shasum -a 256 > "$tmp_dir/before.sha"
python3 "$tool" --repo-root "$repo_root" review --month "2026-08" > "$tmp_dir/review.json"
find "$repo_root/00-Inbox" -type f -print0 | sort -z | xargs -0 shasum -a 256 > "$tmp_dir/after.sha"
cmp "$tmp_dir/before.sha" "$tmp_dir/after.sha"
[[ "$(json_value "$tmp_dir/review.json" count)" == "5" ]]
[[ "$(json_value "$tmp_dir/review.json" writes_performed)" == "False" ]]

# 7) 非法输入失败且不创建文件
before_count="$(find "$repo_root/00-Inbox" -type f | wc -l | tr -d ' ')"
if python3 "$tool" --repo-root "$repo_root" capture \
  --domain "其他" --text "不支持的领域" > "$tmp_dir/invalid.out" 2> "$tmp_dir/invalid.err"; then
  echo "失败：非法领域不应成功" >&2
  exit 1
fi
grep -q '"error"' "$tmp_dir/invalid.err"
if python3 "$tool" --repo-root "$repo_root" capture \
  --domain "装修" --text "测试非法链接" --url "not-a-url" > /dev/null 2> "$tmp_dir/url.err"; then
  echo "失败：非法 URL 不应成功" >&2
  exit 1
fi
grep -q '"error"' "$tmp_dir/url.err"
[[ "$(find "$repo_root/00-Inbox" -type f | wc -l | tr -d ' ')" == "$before_count" ]]
[[ -z "$(find "$repo_root" -type f ! -path "$repo_root/00-Inbox/*" -print -quit)" ]]

echo "测试通过: $skill_dir"
