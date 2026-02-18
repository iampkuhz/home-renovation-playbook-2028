#!/usr/bin/env bash
set -euo pipefail

usage() {
  cat <<'USAGE'
用法:
  inbox_tool.sh upsert-video [参数]
  inbox_tool.sh related [参数]

子命令: upsert-video
  --repo-root <path>   仓库根目录，默认当前目录
  --date <YYYY-MM-DD>  采集日期，默认今天
  --title <text>       主题（必填）
  --url <url>          视频链接（必填）
  --author <text>      作者，默认 待补充
  --platform <text>    平台，默认 bilibili
  --category <text>    类目（必填）
  --system <text>      系统（必填）
  --room <text>        空间，默认 全屋
  --keywords <csv>     关键词，英文逗号分隔
  --summary <text>     内容摘要，默认 待补充
  --comment <text>     用户点评，默认 待补充
  --fit-note <text>    与项目适配判断，默认 待补充

子命令: related
  --repo-root <path>   仓库根目录，默认当前目录
  --category <text>    类目
  --system <text>      系统
  --room <text>        空间
  --keywords <csv>     关键词，英文逗号分隔
  --title <text>       标题关键词
  --exclude <path>     检索排除文件（可选）
USAGE
}

trim() {
  local s="$1"
  s="${s#"${s%%[![:space:]]*}"}"
  s="${s%"${s##*[![:space:]]}"}"
  printf '%s' "$s"
}

yaml_escape() {
  printf '%s' "$1" | sed 's/"/\\"/g'
}

safe_name() {
  local s
  s="$(printf '%s' "$1" | sed 's#[/\\:*?"<>|]#-#g; s/[[:space:]]\+/ /g; s/^ *//; s/ *$//')"
  if [[ -z "$s" ]]; then
    s="未命名"
  fi
  printf '%s' "$s"
}

is_valid_date() {
  [[ "$1" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]]
}

split_keywords() {
  local keywords="$1"
  local term
  local raw=()
  IFS=',' read -r -a raw <<< "$keywords"
  for term in "${raw[@]}"; do
    term="$(trim "$term")"
    if [[ -n "$term" ]]; then
      printf '%s\n' "$term"
    fi
  done
}

collect_related_files() {
  local repo_root="$1"
  local category="$2"
  local system="$3"
  local room="$4"
  local keywords="$5"
  local title="$6"
  local exclude="$7"

  local tmp
  local term
  local terms=()
  local kw_arr=()

  tmp="$(mktemp)"

  for term in "$category" "$system" "$room" "$title"; do
    term="$(trim "$term")"
    if [[ -n "$term" ]]; then
      terms+=("$term")
    fi
  done

  IFS=',' read -r -a kw_arr <<< "$keywords"
  for term in "${kw_arr[@]}"; do
    term="$(trim "$term")"
    if [[ -n "$term" ]]; then
      terms+=("$term")
    fi
  done

  if [[ ${#terms[@]} -eq 0 ]]; then
    rm -f "$tmp"
    return 0
  fi

  for term in "${terms[@]}"; do
    rg -l --fixed-strings "$term" "$repo_root/00-Inbox" 2>/dev/null >> "$tmp" || true
  done

  if [[ -n "$exclude" ]]; then
    sort -u "$tmp" | grep -vF -- "$exclude" | head -n 8 || true
  else
    sort -u "$tmp" | head -n 8 || true
  fi

  rm -f "$tmp"
}

write_video_note() {
  local target="$1"
  local repo_root="$2"
  local date="$3"
  local month="$4"
  local title="$5"
  local url="$6"
  local author="$7"
  local platform="$8"
  local category="$9"
  local system="${10}"
  local room="${11}"
  local summary="${12}"
  local comment="${13}"
  local fit_note="${14}"

  shift 14
  local keywords=()
  local related_rel=()

  local keyword_mode="keywords"
  for item in "$@"; do
    if [[ "$item" == "__RELATED__" ]]; then
      keyword_mode="related"
      continue
    fi
    if [[ "$keyword_mode" == "keywords" ]]; then
      keywords+=("$item")
    else
      related_rel+=("$item")
    fi
  done

  if [[ ${#keywords[@]} -eq 0 ]]; then
    keywords=("待补充")
  fi

  {
    echo "---"
    echo "类型: 收件"
    echo "信息类型: 视频"
    echo "采集日期: $date"
    echo "月份: $month"
    echo "状态: 原始"
    echo "主题: \"$(yaml_escape "$title")\""
    echo "分类: \"$(yaml_escape "$category")\""
    echo "系统: \"$(yaml_escape "$system")\""
    echo "空间: \"$(yaml_escape "$room")\""
    echo "关键词:"
    for kw in "${keywords[@]}"; do
      echo "  - \"$(yaml_escape "$kw")\""
    done
    echo "来源:"
    echo "  平台: \"$(yaml_escape "$platform")\""
    echo "  链接: \"$(yaml_escape "$url")\""
    echo "  作者: \"$(yaml_escape "$author")\""
    echo "洞察:"
    echo "  摘要: \"$(yaml_escape "$summary")\""
    echo "  用户点评: \"$(yaml_escape "$comment")\""
    echo "  适配判断: \"$(yaml_escape "$fit_note")\""
    echo "关联:"
    echo "  需求: []"
    echo "  方案: []"

    if [[ ${#related_rel[@]} -eq 0 ]]; then
      echo "  关联收件箱: []"
    else
      echo "  关联收件箱:"
      for rel in "${related_rel[@]}"; do
        echo "    - \"$(yaml_escape "$rel")\""
      done
    fi

    echo "---"
    echo
    echo "# 收件箱 - $title"
    echo
    echo "## 摘要"
    echo "$summary"
    echo
    echo "## 个人点评"
    echo "$comment"
    echo
    echo "## 适配判断"
    echo "$fit_note"
    echo
    echo "## 来源"
    echo "- $url"
    echo
    echo "## 本地关联候选（自动）"

    if [[ ${#related_rel[@]} -eq 0 ]]; then
      echo "- 暂未检索到关联收件箱"
    else
      for rel in "${related_rel[@]}"; do
        echo "- [[${rel%.md}]]"
      done
    fi

    echo
    echo "## 引导建议（自动）"
    echo "### 需求调整候选"
    echo '- 检查关联条目是否重复出现同一约束，必要时更新 `10-Workflow/12-Requirements/`。'
    echo "### 方案修改候选"
    echo '- 基于当前视频适配判断，在 `10-Workflow/13-Options/` 增加简化版与完整版对比。'
  } > "$target"
}

cmd="${1:-}"
if [[ -z "$cmd" ]]; then
  usage
  exit 1
fi
shift || true

case "$cmd" in
  upsert-video)
    repo_root="$(pwd)"
    date="$(date +%F)"
    title=""
    url=""
    author="待补充"
    platform="bilibili"
    category=""
    system=""
    room="全屋"
    keywords=""
    summary="待补充"
    comment="待补充"
    fit_note="待补充"

    while [[ $# -gt 0 ]]; do
      case "$1" in
        --repo-root)
          repo_root="$2"; shift 2 ;;
        --date)
          date="$2"; shift 2 ;;
        --title)
          title="$2"; shift 2 ;;
        --url)
          url="$2"; shift 2 ;;
        --author)
          author="$2"; shift 2 ;;
        --platform)
          platform="$2"; shift 2 ;;
        --category)
          category="$2"; shift 2 ;;
        --system)
          system="$2"; shift 2 ;;
        --room)
          room="$2"; shift 2 ;;
        --keywords)
          keywords="$2"; shift 2 ;;
        --summary)
          summary="$2"; shift 2 ;;
        --comment)
          comment="$2"; shift 2 ;;
        --fit-note)
          fit_note="$2"; shift 2 ;;
        *)
          echo "未知参数: $1" >&2
          exit 1 ;;
      esac
    done

    if ! is_valid_date "$date"; then
      echo "日期格式错误，需为 YYYY-MM-DD: $date" >&2
      exit 1
    fi

    if [[ -z "$title" || -z "$url" || -z "$category" || -z "$system" ]]; then
      echo "upsert-video 缺少必填参数：--title --url --category --system" >&2
      exit 1
    fi

    if [[ ! -d "$repo_root/00-Inbox" ]]; then
      echo "未找到目录: $repo_root/00-Inbox" >&2
      exit 1
    fi

    month="${date:0:7}"
    inbox_dir="$repo_root/00-Inbox/$month"
    mkdir -p "$inbox_dir"

    existing="$(rg -l --fixed-strings "$url" "$repo_root/00-Inbox" 2>/dev/null | head -n 1 || true)"

    mode="created"
    if [[ -n "$existing" ]]; then
      target="$existing"
      mode="updated"
    else
      target="$inbox_dir/收件箱 - $date - 视频 - $(safe_name "$title").md"
    fi

    keyword_arr=()
    while IFS= read -r line; do
      keyword_arr+=("$line")
    done < <(split_keywords "$keywords")

    related_abs=()
    while IFS= read -r line; do
      related_abs+=("$line")
    done < <(collect_related_files "$repo_root" "$category" "$system" "$room" "$keywords" "$title" "$target")

    related_rel=()
    for abs in "${related_abs[@]+${related_abs[@]}}"; do
      if [[ -n "$abs" ]]; then
        related_rel+=("${abs#"$repo_root"/}")
      fi
    done

    write_video_note "$target" "$repo_root" "$date" "$month" "$title" "$url" "$author" "$platform" "$category" "$system" "$room" "$summary" "$comment" "$fit_note" "${keyword_arr[@]+${keyword_arr[@]}}" "__RELATED__" "${related_rel[@]+${related_rel[@]}}"

    echo "mode=$mode"
    echo "file=$target"
    echo "month=$month"
    echo "related_count=${#related_rel[@]}"
    ;;

  related)
    repo_root="$(pwd)"
    category=""
    system=""
    room=""
    keywords=""
    title=""
    exclude=""

    while [[ $# -gt 0 ]]; do
      case "$1" in
        --repo-root)
          repo_root="$2"; shift 2 ;;
        --category)
          category="$2"; shift 2 ;;
        --system)
          system="$2"; shift 2 ;;
        --room)
          room="$2"; shift 2 ;;
        --keywords)
          keywords="$2"; shift 2 ;;
        --title)
          title="$2"; shift 2 ;;
        --exclude)
          exclude="$2"; shift 2 ;;
        *)
          echo "未知参数: $1" >&2
          exit 1 ;;
      esac
    done

    if [[ -z "$category" && -z "$system" && -z "$room" && -z "$keywords" && -z "$title" ]]; then
      echo "related 需要至少一个检索条件：--category/--system/--room/--keywords/--title" >&2
      exit 1
    fi

    if [[ ! -d "$repo_root/00-Inbox" ]]; then
      echo "未找到目录: $repo_root/00-Inbox" >&2
      exit 1
    fi

    related_abs=()
    while IFS= read -r line; do
      related_abs+=("$line")
    done < <(collect_related_files "$repo_root" "$category" "$system" "$room" "$keywords" "$title" "$exclude")

    echo "## 关联收件箱"
    if [[ ${#related_abs[@]} -eq 0 ]]; then
      echo "- 暂未检索到关联收件箱"
    else
      for abs in "${related_abs[@]+${related_abs[@]}}"; do
        echo "- ${abs#"$repo_root"/}"
      done
    fi

    echo
    echo "## 需求调整候选"
    echo '- 若同类条目持续出现，补充或收紧 `10-Workflow/12-Requirements/` 的边界条件。'
    echo "- 将高频关键词沉淀为明确约束（例如线缆规格、机柜大小、设备数量上限）。"

    echo
    echo "## 方案修改候选"
    echo '- 在 `10-Workflow/13-Options/` 维护简化版/完整版方案对比。'
    echo "- 对关联条目中重复出现的 BOM 项进行合并与取舍。"
    ;;

  *)
    usage
    exit 1
    ;;
esac
