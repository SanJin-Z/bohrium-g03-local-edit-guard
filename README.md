# G03 Local Edit Version Guard

面向科研插图的局部对象编辑与连续版本保护。生图模型只负责目标区域的外观修改；脚本以指定历史版本为唯一底图，将编辑结果限制在目标蒙版内，并生成真实前后对照和案例契约文件。

## 文件

- `SKILL.md`：完整触发条件、选版规则、生图提示、连续轮次及验收流程。
- `scripts/edit_guard.py`：输入盘点、底图锁定、显式配准、ROI/多边形合成、像素审计、前后对照和契约交付。
- `selftest/selftest.py`：在系统临时目录生成合成夹具并执行回归，不把图片写入 Skill 包。
- `SUBMISSION.md`：任务范围、实现与实际验证结果。

## 运行条件

Python 3、Pillow，以及运行环境提供的参考图编辑/生图工具。脚本不调用模型、不需要网络，也不保存任何凭证。所有路径均在调用时给出；评测环境的 Skill 根目录为 `/skills/weekly-skill`。

## 最小调用顺序

```bash
SKILL_DIR=/skills/weekly-skill
python3 "$SKILL_DIR/scripts/edit_guard.py" inventory --input /input --output /app/work/inventory.json
python3 "$SKILL_DIR/scripts/edit_guard.py" lock --base <任务指定的底图> --version-id <版本ID> --case /input/case.json --work /app/work/r01-a01
# 将 locked_base.png 作为第一参考图调用图像编辑工具，保存 generated.png。
python3 "$SKILL_DIR/scripts/edit_guard.py" composite --work /app/work/r01-a01 --edited /app/work/r01-a01/generated.png --roi <x0 y0 x1 y1>
python3 "$SKILL_DIR/scripts/edit_guard.py" compare --work /app/work/r01-a01
python3 "$SKILL_DIR/scripts/edit_guard.py" accept --work /app/work/r01-a01 --target-confirmed --protected-content-confirmed --fusion-confirmed --notes '<实际目视检查结论>'
# 按 SKILL.md 写清实际修改、底图版本和完整 SHA-256。
python3 "$SKILL_DIR/scripts/edit_guard.py" finalize --case /input/case.json --work /app/work/r01-a01 --changes /app/work/changes.md --output /app/output
```

默认拒绝尺寸变化。只有工具附加边带已明确裁除、剩余图像与底图纵横比一致时，才可使用 `--crop-edited` 和 `--resize-edited`；脚本允许最多 0.5% 的比例误差，配准结果仍需目视检查。多轮修改必须为每轮、每次重试使用新目录，并从任务指定版本或上一轮已验收图重新锁定。

## 本地回归

```bash
python3 selftest/selftest.py
```

测试覆盖历史版本哈希锁定、保护区零变化、显式目视验收、契约交付、连续轮次继承、ROI 内保护对象、未验收父轮与额外契约字段拒绝、错误哈希与尺寸拒绝、显式配准、无变化拒绝、诚实失败契约交付及内向羽化。测试使用合成像素夹具，不代表官方隐藏案例成绩。

## 保证边界

脚本保证最终图在**目标蒙版外及显式保护蒙版内**与锁定底图的解码像素一致，并记录模型原始越界改动。目标语义、未标出的细小内容和边缘融合仍需 Agent 实际打开对照图验收。本 Skill 不用于从零绘图、整图重设计、成组文字翻译排版或关系图连线纠错。
