SHELL := /bin/bash

.PHONY: validate test

validate:
	@if [[ -z "$(DIR)" ]]; then \
		echo "用法: make validate DIR=<skill-root>/<name>"; \
		exit 1; \
	fi
	@if [[ ! -d "$(DIR)" ]]; then \
		echo "目录不存在: $(DIR)"; \
		exit 1; \
	fi
	@skill_dir="$(DIR)"; \
	skill_name="$$(basename "$$skill_dir")"; \
	if ! [[ "$$skill_name" =~ ^[a-z0-9-]{1,64}$$ ]]; then \
		echo "skill 名称不符合正则 ^[a-z0-9-]{1,64}$$: $$skill_name"; \
		exit 1; \
	fi; \
	if ! [[ "$$skill_name" =~ ^feipi-[a-z0-9]+-[a-z0-9-]+$$ ]]; then \
		echo "skill 名称需匹配 feipi-<action>-<target...>: $$skill_name"; \
		exit 1; \
	fi; \
	action="$${skill_name#feipi-}"; \
	action="$${action%%-*}"; \
	allowed_actions="coding gen read write analyze review test debug refactor docs data git web ops build deploy migrate automate monitor summarize translate design planning"; \
	if ! echo " $$allowed_actions " | grep -q " $$action "; then \
		echo "action 不在允许字典中: $$action"; \
		exit 1; \
	fi; \
	required=("SKILL.md" "agents/openai.yaml" "scripts/test.sh" "references/test_cases.txt"); \
	for rel in "$${required[@]}"; do \
		if [[ ! -f "$$skill_dir/$$rel" ]]; then \
			echo "缺少文件: $$skill_dir/$$rel"; \
			exit 1; \
		fi; \
	done; \
	if [[ ! -x "$$skill_dir/scripts/test.sh" ]]; then \
		echo "scripts/test.sh 必须可执行"; \
		exit 1; \
	fi; \
	fm="$$(awk 'NR==1 && $$0=="---" {in_fm=1; next} in_fm && $$0=="---" {exit} in_fm {print}' "$$skill_dir/SKILL.md")"; \
	if ! echo "$$fm" | grep -q "^name: $$skill_name$$"; then \
		echo "frontmatter 的 name 必须与目录名一致"; \
		exit 1; \
	fi; \
	if ! echo "$$fm" | grep -q '^description:[[:space:]].\+'; then \
		echo "frontmatter 的 description 不能为空"; \
		exit 1; \
	fi; \
	description="$$(echo "$$fm" | sed -n 's/^description:[[:space:]]*//p' | head -n 1)"; \
	desc_len="$$(echo "$$description" | awk '{print length($$0)}')"; \
	if [[ "$$desc_len" -gt 1024 ]]; then \
		echo "description 长度不能超过 1024"; \
		exit 1; \
	fi; \
	if echo "$$fm" | grep -Ei 'anthropic|claude' >/dev/null; then \
		echo "frontmatter 禁止包含 anthropic/claude"; \
		exit 1; \
	fi; \
	other="$$(echo "$$fm" | sed '/^name:/d;/^description:/d;/^[[:space:]]*$$/d')"; \
	if [[ -n "$$other" ]]; then \
		echo "frontmatter 只能保留 name/description，检测到多余字段:"; \
		echo "$$other"; \
		exit 1; \
	fi; \
	line_count="$$(wc -l < "$$skill_dir/SKILL.md" | tr -d ' ')"; \
	if [[ "$$line_count" -gt 500 ]]; then \
		echo "SKILL.md 建议不超过 500 行，当前: $$line_count"; \
		exit 1; \
	fi; \
	echo "验证通过: $$skill_dir"

test:
	@if [[ -z "$(SKILL)" ]]; then \
		echo "用法: make test SKILL=<name>"; \
		exit 1; \
	fi
	@skill_name="$(SKILL)"; \
	if [[ -x "skills/$$skill_name/scripts/test.sh" ]]; then \
		skill_dir="skills/$$skill_name"; \
	elif [[ -x ".agents/skills/$$skill_name/scripts/test.sh" ]]; then \
		skill_dir=".agents/skills/$$skill_name"; \
	else \
		echo "未找到可执行测试脚本: skills/$$skill_name/scripts/test.sh 或 .agents/skills/$$skill_name/scripts/test.sh"; \
		exit 1; \
	fi; \
	"$$skill_dir/scripts/test.sh"
