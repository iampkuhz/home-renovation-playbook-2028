#!/usr/bin/env bash
set -euo pipefail

skill_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
skill_name="$(basename "$skill_dir")"

if ! [[ "$skill_name" =~ ^feipi-[a-z0-9]+-[a-z0-9]+-[a-z0-9-]+$ ]]; then
  echo "skill 名称需匹配 feipi-<domain>-<action>-<object...>: $skill_name" >&2
  exit 1
fi

required=(
  "SKILL.md"
  "agents/openai.yaml"
  "scripts/inbox_tool.py"
  "scripts/housing_tool.py"
  "scripts/summary_workflow.py"
  "scripts/record_layout.py"
  "scripts/frame_review.py"
  "scripts/delivery_bundle.py"
  "references/frame-retention.md"
  "scripts/migrate_layout.py"
  "scripts/test.sh"
  "tests/run.sh"
  "references/inbox-field-spec.md"
  "references/renovation-summary.md"
  "references/test_cases.txt"
)
for rel in "${required[@]}"; do
  [[ -f "$skill_dir/$rel" ]] || { echo "缺少文件: $skill_dir/$rel" >&2; exit 1; }
done

[[ -x "$skill_dir/scripts/test.sh" ]] || { echo "scripts/test.sh 必须可执行" >&2; exit 1; }
[[ -x "$skill_dir/scripts/validate.sh" ]] || { echo "scripts/validate.sh 必须可执行" >&2; exit 1; }
[[ -x "$skill_dir/scripts/inbox_tool.py" ]] || { echo "scripts/inbox_tool.py 必须可执行" >&2; exit 1; }

frontmatter="$(awk 'NR==1 && $0=="---" {active=1; next} active && $0=="---" {exit} active {print}' "$skill_dir/SKILL.md")"
grep -q "^name: $skill_name$" <<< "$frontmatter" || { echo "frontmatter name 与目录名不一致" >&2; exit 1; }
grep -q '^description: .\+' <<< "$frontmatter" || { echo "frontmatter description 不能为空" >&2; exit 1; }
extra="$(sed '/^name:/d;/^description:/d;/^[[:space:]]*$/d' <<< "$frontmatter")"
[[ -z "$extra" ]] || { echo "frontmatter 只能包含 name 和 description" >&2; exit 1; }

grep -Eq '^version: [0-9]+$' "$skill_dir/agents/openai.yaml" || { echo "openai.yaml version 必须是整数" >&2; exit 1; }
grep -q 'default_prompt: "使用 \$feipi-housing-capture-inbox ' "$skill_dir/agents/openai.yaml" || { echo "default_prompt 必须显式调用目标 skill" >&2; exit 1; }

validation_cache="$(mktemp -d)"
trap 'rm -rf "$validation_cache"' EXIT
PYTHONPYCACHEPREFIX="$validation_cache" python3 -m py_compile "$skill_dir/scripts/inbox_tool.py" "$skill_dir/scripts/housing_tool.py" "$skill_dir/scripts/summary_workflow.py" "$skill_dir/scripts/record_layout.py" "$skill_dir/scripts/migrate_layout.py" "$skill_dir/scripts/frame_review.py" "$skill_dir/scripts/delivery_bundle.py"

echo "验证通过: $skill_dir"
