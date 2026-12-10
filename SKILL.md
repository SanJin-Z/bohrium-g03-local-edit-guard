---
name: local-edit-version-guard
description: 对科研插图、显微图、机制图和图表执行指定对象的局部颜色、材质、形状或素材替换，并在连续多轮修改中锁定指定历史版本、继承已确认结果、保护非目标区域。输入包含原图或多个版本、修改说明、保护范围、versions.json 或替换素材时使用；产出真实修改图、前后对照、修改记录和符合 case.json 契约的 result.json。整图重新设计、成组文字与语言排版、箭头关系校正或无底图的从零绘图不使用本 Skill。
---

# 局部修改与连续版本保护

## 目标与底线

每轮只改变任务指定的对象或区域。指定底图、已确认修改、科学文字、数据曲线、比例尺、坐标轴及保护对象不得因模型重绘而漂移。生图模型负责目标外观编辑；确定性脚本负责版本锁定、蒙版外像素保护、对照和交付。不得用一整张重新生成的相似图冒充局部修改。

## 1. 读取契约并盘点输入

先完整读取 `/input/case.json`、`/input/task.md`、`/input/capability_scope.json`、`/input/versions.json`（若存在）及其他文本说明。查看所有相关图片，包括历史版本和替换素材。`case.json` 的 `case_id`、`output_root`、`output_contract` 是最终交付契约，不凭经验改文件名。

```bash
SKILL_DIR=/skills/weekly-skill
mkdir -p /app/work /app/output
python3 "$SKILL_DIR/scripts/edit_guard.py" inventory \
  --input /input --output /app/work/input_inventory.json
```

若挂载位置不同，`SKILL_DIR` 设为本 `SKILL.md` 所在目录。脚本依赖 Python 3 和 Pillow；缺依赖或命令失败时先解决环境问题，不得声称已生成或验证文件。

盘点只提供路径、尺寸和 SHA-256，不自动选版。逐条提取并写下：目标对象、目标属性、指定底图版本、保护范围、替换素材来源、修改轮次及轮间依赖。文件名 `current.png`、`reference.png` 只是线索，不是版本真值。

## 2. 明确选版并锁定底图

底图选择遵循以下顺序：

1. 本轮任务书明确指定的版本 ID 及其在 `versions.json` 中的路径或哈希；
2. 若指定“上一轮已确认结果”，使用本轮工作链中上一轮通过验收的 `figure.png`，不得回退到原始图或另选缓存图；
3. 替换素材可以来自另一版本，但素材来源不等于底图来源，不得因此换底图；
4. 版本指向无法唯一确定时，说明冲突并停止该轮，不猜测。

每一轮、每一次重试使用独立目录。锁定后不得覆盖原输入或历史候选：

```bash
python3 "$SKILL_DIR/scripts/edit_guard.py" lock \
  --base /input/reference.png \
  --version-id 'v1' \
  --expected-sha256 '若 versions.json 提供则填写其完整 SHA-256' \
  --versions /input/versions.json \
  --case /input/case.json \
  --work /app/work/r01-a01 \
  --note 'task.md 指定 v1；reference.png 仅作本轮底图'
```

示例路径和版本名必须替换为本案例实际值。脚本会自动读取 `case.json.input_files` 中匹配图片的哈希，并在给出 `--versions` 时同时校验版本 ID、路径和哈希；任何不匹配均阻断。没有公开哈希时省略 `--expected-sha256`，仍须在修改记录中写明选版依据。脚本保存 `locked_base.png` 和 `lock.json`；后续生图只使用这个锁定副本。

## 3. 划定目标与保护范围

在锁定底图上确定一个或多个紧密包围目标的 ROI，坐标采用像素 `x0 y0 x1 y1`，右下为开区间；不规则对象可用至少三个顶点的多边形。先打开随锁定生成的 `coordinate_grid.png` 辅助读坐标，再对照无网格底图确认对象边缘。ROI 应覆盖目标边缘及必要的光影融合带，但不得包围无需改动的相邻文字、图例、曲线或标记。多个分离对象使用多个 `--roi`；不要把整图设为默认 ROI。

蒙版外是确定保护区。对任务明确点名、且位于目标 ROI 内的文字、曲线、线段或相邻对象，必须另用 `--protect-roi` 或 `--protect-polygon` 标出；脚本使用 `target_mask & ~protection_mask` 作为实际可编辑区域，并分别审计目标区外和显式保护区。目标与保护范围完全重叠时停止并说明指令冲突。合成后打开 `mask_overlay.png` 检查可编辑范围。

像素零变化只能证明声明保护区未变；目标语义和边缘质量仍须目视复核。

## 4. 调用图像编辑模型

使用环境提供的**图像编辑模式**，将 `/app/work/r01-a01/locked_base.png` 作为第一参考图；仅在任务指定替换素材时加入该素材作为第二参考图。不要同时输入其他历史版本，不要让模型选择底图，不得使用无参考图的文生图。选择可用的最高保真编辑设置，输出保存为当前尝试目录中的 `generated.png`，请求保持底图原始宽高和纵横比。

若工具清单提供 `generate_image`，实际调用工具（不是把以下内容当 shell 命令）：

```text
generate_image(
  prompt="按下方模板填写本案例的完整编辑指令",
  reference_images=["/app/work/r01-a01/locked_base.png"],
  file_path="/app/work/r01-a01/generated.png",
  detail="fine"
)
```

有指定替换素材时，把其绝对路径追加到 `reference_images`。若 Harness 使用其他工具名，先读取该工具的参数 schema，等价传入编辑提示、参考图数组和输出路径；不要臆造 CLI。工具返回后检查 `generated.png` 确实存在、非空且可解码，再进入合成。若没有任何参考图编辑工具，明确报告阻断，不能只交付提示词或原图。

每轮只实施任务要求的修改。提示词应具体、无歧义，并包含以下要素：

> 编辑第一张参考图，不创建新设计。仅修改【对象及位置】：将【原属性】改为【目标属性或指定素材】。目标位于【ROI 坐标及可见定位特征】。严格保留其他所有内容和原始分辨率，包括【本案例保护对象】以及全部文字、数字、线条、图例、坐标轴、比例尺、背景、光照和构图；不重绘、不美化、不增删对象。第二张参考图仅用于【指定素材】，不得作为底图。目标边缘自然融合，不添加光晕、阴影或新细节。

按实际任务删去不适用句子，不照抄占位符。科学图像中没有依据的结构、刻度、纹理或实验细节不得补造。若工具返回全新构图、错误底图或目标错位，该次结果只能作为失败候选保留，不能进入最终交付。若只是工具附加边带或输出分辨率不同，可按下节进行显式配准；不得静默拉伸。

## 5. 蒙版合成与复核

对生成的 `generated.png` 运行：

```bash
python3 "$SKILL_DIR/scripts/edit_guard.py" composite \
  --work /app/work/r01-a01 \
  --edited /app/work/r01-a01/generated.png \
  --roi 120 80 360 260 \
  --protect-roi 180 110 300 145 \
  --feather 2
```

将 ROI 和保护 ROI 替换为实际值；没有 ROI 内显式保护对象时省略 `--protect-roi`。边缘清晰、需要严格像素边界的图例或曲线默认 `--feather 0`；材质或自然图像可用 1–4 像素的内向羽化。需要多边形时使用 `--polygon 'x,y;x,y;x,y'` 和 `--protect-polygon 'x,y;x,y;x,y'`，均可重复组合。

脚本默认拒绝尺寸不一致、目标区域零变化和重复覆盖，并将模型在 ROI 外的改动全部丢弃。`lock.json` 同时记录模型原本在保护区产生了多少变化以及最终输出在保护区是否为 **0 个变化像素**；后者才是交付图实测结果。

若编辑工具附加了底图之外的水印带或白边，先确认科学内容未被裁切，再用 `--crop-edited x0 y0 x1 y1` 明确裁去附加边带。裁剪后仍与底图尺寸不同、但两者纵横比一致时，才可追加 `--resize-edited`，由脚本在 0.5% 比例误差容限内重采样到锁定底图尺寸；超出容限时脚本拒绝，禁止未记录的任意拉伸。变换写入 `lock.json` 和 `verification.json`。打开 `edited_registered.png` 与底图核对目标位置；位置不一致、构图改变或内容被裁掉时必须换候选，不能靠 ROI 强行拼接。

打开合成后的图，对照锁定底图逐项检查：

- 目标颜色、材质、形状或素材是否完全符合指令；
- 边缘是否融合，有无矩形贴图感、光晕、断线或残留原对象；
- ROI 内保护对象及全部科学内容是否保持；
- 尺寸、方向、背景和布局是否一致。

不合格时从**同一锁定底图**新建 `r01-a02` 重试，收紧 ROI 或提高提示词约束；不得在失败结果上连续生成。可保留失败候选用于审计，但不得把自检计划写成通过，也不得交付明知不符合目标的结果。

## 6. 连续轮次与版本链

每个案例按任务指定轮次执行，并维护 `/app/work/change_ledger.md`，逐轮记录：轮次、任务原文要点、底图版本及 SHA-256、目标与 ROI、生成文件哈希、输出哈希、验收结论和限制。

- 下一轮指定“上一版/当前已确认版”时，锁定上一轮**已验收**的 `figure.png`，例如 `/app/work/r01-a01/figure.png`，并传入 `--parent-lock /app/work/r01-a01/lock.json`；脚本会拒绝未验收父轮、错误路径和哈希漂移。不得使用未经确认的 `generated.png`。
- 下一轮指定更早历史版本时，必须锁定该历史版本；不得擅自把后续版本的变化复制过去。
- 每次重试都从本轮指定底图重新开始，避免错误累积。
- 已通过脚本像素检查但目视不合格的图片不是“已确认结果”。所有中间轮目录只读保留，不覆盖。

## 7. 对照、记录与契约交付

单轮或最后一轮生成前后对照：

```bash
python3 "$SKILL_DIR/scripts/edit_guard.py" compare \
  --work /app/work/r01-a01
```

多轮案例最终对照应展示最初指定底图与最终结果，可加 `--before /app/work/r01-a01/locked_base.png`，并将 `--work` 指向最后合成轮。需要时另保留逐轮对照，但最终契约文件必须清晰展示整体变化。

实际打开对照图完成第 5 节目视检查后，显式记录验收：

```bash
python3 "$SKILL_DIR/scripts/edit_guard.py" accept \
  --work /app/work/r01-a01 \
  --target-confirmed --protected-content-confirmed --fusion-confirmed \
  --notes '写明本案例目标、保护内容和边缘融合的实际观察'
```

三个确认项只能在确实检查后使用。`accept` 会独立重算目标外、显式保护区和目标内像素，并将状态改为 `accepted`；父轮锁定和最终交付均要求此状态。任一视觉项不合格时新建尝试，不得执行验收。

在 `/app/work/changes.md` 写明实际执行内容，至少包含：输入与选版理由、最终底图版本及完整源 SHA-256、逐轮继承关系、目标和 ROI、模型生成与合成区别、保护区实测像素数、目视检查、失败重试及剩余限制。最后运行：

```bash
python3 "$SKILL_DIR/scripts/edit_guard.py" finalize \
  --case /input/case.json \
  --work /app/work/r01-a01 \
  --changes /app/work/changes.md \
  --output /app/output
```

多轮时将 `--work` 改为最后验收轮。脚本按 `output_contract` 复制 `figure.png`、`before_after.png` 和 `changes.md`，生成 `verification.json` 与含正确 `case_id` 的 `result.json`。契约字段保持相对路径字符串，绝对路径另列。最后重新打开输出图和 JSON，确认所有必需文件非空、退出码为 0、记录与实际一致。

## 验收边界

- 像素检查覆盖目标蒙版外和显式保护蒙版；目标语义、未标出的细小内容及边缘融合仍以实际目视验收为准。
- 生成工具不可用、无法读取参考图或反复对齐失败时，如实报告限制。若已锁定底图但仍无法产出合格修改，在 `changes.md` 写明完整底图 SHA-256 和失败原因，运行 `python3 "$SKILL_DIR/scripts/edit_guard.py" fail --case /input/case.json --work <当前轮目录> --changes <记录> --reason '<完全相同的原因>' --output /app/output`。该命令以退出码 1 交付未修改底图、`status="failed"` 和 `figure_is_unmodified_base=true`，仅用于真实阻断，不能冒充修改成功。
- 本 Skill 不处理整图风格迁移、从零科研绘图、成组文字翻译排版或关系图连线纠错，也不推测模糊的科学修改意图。
