# 最终画面保留复核

截取前的 frame_plan.json 说明“想核验什么”，截取后的 frame_review.json 说明“实际看到了什么、为什么还需要保存”。首帧加0–5张是上限，不是配额。

1. 完成实际读图和 record_observations.py 登记。取得更新后的 manifest，运行：

```bash
python3 "$SKILL_DIR/scripts/housing_tool.py" --repo-root "$REPO_ROOT" review-frames --manifest "$OUTPUT_DIR/extraction_manifest.json"
```

2. 按回执中的 schema、source_digest 和每个非首帧 ID 写 decisions.json。每张非首帧都必须出现一次，包括排除项。依据必须引用该帧 OCR 或画面观察 artifact 的实际文字，不能用别帧或口播代替。

```json
{
  "schema": "feipi-frame-retention-v1",
  "source_digest": "复制上述回执的来源指纹",
  "decisions": [
    {
      "artifact_id": "frame-002",
      "retain": true,
      "title": "柜门与开放格深浅对比",
      "purpose": "comparison",
      "reason": "同一张图标出了柜门浅、开放格深，能直观看到配色关系，补足文字描述。",
      "evidence": {"artifact_id": "实际观察ID", "quote": "该帧观察文件中实际存在的一段原文"}
    },
    {"artifact_id": "frame-003", "retain": false, "reason": "只有人物口播，重复转写且没有待纠正的术语或数字。"}
  ]
}
```

用途允许 dimension（尺寸）、comparison（对比）、method（做法）、diagram（图解）、example（实物外观示例）、subtitle_verification（转写核验）。后者另写 question，明确具体 ASR 疑点；不能只写“核验字幕”。标题和理由具体到对象及新增信息，不用“内容核验”“历史画面保留”。排除项可以因不清晰、重复、无新增信息或不足以证明预期内容，不要为了满足数量保留。

3. 提交真实决定：

```bash
python3 "$SKILL_DIR/scripts/housing_tool.py" --repo-root "$REPO_ROOT" review-frames --manifest "$OUTPUT_DIR/extraction_manifest.json" --decisions-file "$OUTPUT_DIR/decisions.json"
```

脚本生成 frame_review.json，再执行摘要 finalize。缺失决定、跨帧引用、未读帧、来源变化或超限都在发布前拒绝。首帧无需额外决定。装修摘要只发布实际支撑所选要点的画面，首帧和图文原图也适用。未入选的画面与这次决定保存在提取证据中。

人物字幕帧只有在**解决摘要必须保留的关键疑点**时才保留。纠正不影响选型的同音字、核对已省略的宣传数字，或者只确认否定句却仍无法确定推荐选项，不构成足够用途。核对身高的字幕不能解决台面高度疑点；其余普通人物口播默认排除。

以实际可见价值判断。外凸拉手的附着物可以展示形态与清洁位置，附着物成因在来源没有说明时保留未知。水槽画面可以展示外观。只有讲解人物或重复口播的画面排除，已使用的补帧预算保持累计。摘要可依据完整文字。

历史迁移也逐张复核，migrate_layout.py --selections 中每个记录提供 frame_review，格式相同。原始批次保持字节不变并留在忽略目录；最终附件只保留通过复核的画面。脚本验证引用绑定与结构，语义质量由实际读图的宿主负责，不声称机器自动证明图片有用。
