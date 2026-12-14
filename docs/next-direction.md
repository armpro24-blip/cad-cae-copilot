# 下一步方向：做精，不做多（2026-12-13）

> 这是一份提议，尚未定稿。数字为本地统计（`git ls-files` 按文件名分组，属估算），外部结论附来源。

## 一句话结论

**把产品定位收窄为「可信的 CAD ↔ CAE 闭环」**：
工程师用一句话改模型、重算，就能拿到一个**敢不敢信**的结论。
通用的文字生成 CAD 已有人做到领先，我们不在广度上去追，而是把**分析结果的可信度**和
**改一处、重算、前后对比**这个闭环做到最顺手；不在这条线上的功能，先隐藏，再删除。

## 为什么是这个方向（证据）

1. **CAD 生成这条赛道已有领先者，而且领先得很「薄」。**
   [build123d-mcp](https://github.com/pzfreo/build123d-mcp) 是一个只做
   「执行 + 渲染 + 测量 + 校验」的精简服务器，在 CADGenBench 上排名靠前；但作者自己的对照显示，
   在 Opus 5 上用和不用它，总分只差 0.6391 对 0.6268，编辑任务 +0.085，生成任务反而 −0.035
   （[作者文章](https://experimentsin3d.substack.com/p/i-asked-claude-what-would-help-it)）。
   说明强模型 + 通用 harness 已经很会写 CAD，工具层能加的分有限。我们的生成能力与它大致相当
   （上次自测两组正确率相同），再往这里堆功能回报低。

2. **CAE agent 的研究给出的答案是「通用 harness + 执行反馈 + 领域知识」，不是更多专用模块。**
   一篇 2026 年的论文发现，单个通用 agent 在相同信息和修复预算下，追平甚至超过多 agent 的专用
   CAE 系统（FoamBench 96.4% 对 88.2%）；真正起作用的是**执行反馈修复**（71.8%→96.4%）和
   **求解器教程这类领域知识**（80.9%→96.4%），脚本化的反思不加分
   （[arXiv 2609.03718](https://arxiv.org/abs/2609.03718)）。
   ⇒ 我们的设计研究流水线、代理模型、多部件优化这类「编排型」功能，大概率不是用户真正缺的。

3. **最像我们的竞品，卖点恰好是「诚实的结论」。**
   [Loadpath](https://github.com/Graydyne/loadpath)（CalculiX + Gmsh，MCP 25 个工具）每次给出一句话结论
   + 可信等级（可信 / 有保留 / 不可信），检查力平衡、峰值应力网格收敛、奇异点（排除出结论），
   不通过的结果不展示。它的 agent 基准有 60 题，其中 11 个「陷阱」，用「没有自信的错误答案」来评分。
   这和我们的 credibility 分级、奇异峰值标记、陈旧几何拒绝是同一个思路——说明方向对，
   也说明**这块要做到用户一眼能看懂，而不是藏在 JSON 字段里**。

4. **工具设计的共识：少而精，按工作流合并，难的东西渐进披露。**
   Anthropic 的工具设计指南建议合并成少数高价值工具、返回人能读的上下文、提供简洁/详细两档输出
   （[Writing tools for agents](https://www.anthropic.com/engineering/writing-tools-for-agents)）；
   Claude Code 团队说「加一个工具的门槛很高，因为模型多了一个要考虑的选项」，
   并且要定期回头看哪些工具已经变成束缚（[Seeing like an agent](https://claude.dev/blog/seeing-like-an-agent/)）。
   我们目前注册了 **86 个工具**；服务器自己的说明里，核心循环只用 5 个。

## 现状：体量和它的去向

| 范围 | 代码行 | 测试行 | 判断 |
|---|---:|---:|---|
| 后端 `aieng-ui/backend` | 76.6k | 60.2k | 核心，但 `cad_generation.py` 一个文件 10.8k 行 |
| 核心库 `aieng/src` | 71.4k | 56.4k | 核心 + 大量实验 |
| 前端 | 22.6k | 8.6k | 保留 |
| 旧 FreeCAD 适配 `legacy/` | 20.6k | 12.1k | 已非运行时，只剩 release.yml 引用 |
| 全仓测试 | — | 128.6k（405 个文件） | 最大一个 `test_api.py` 达 14.3k 行 |

按功能族（文件名归类，估算）：

| 功能族 | 代码 / 测试 | 在主线闭环上吗 | 建议 |
|---|---|---|---|
| 设计研究 PR1–6、代理模型、晋升 | 6.9k / 6.8k，`opt.*` 19 个工具 | 否 | 删除；保留 `opt.sizing_sweep` / `opt.doe_sizing_study`，LHS 采样用 `scipy.stats.qmc` |
| 其中 `design_study_promotion`、`optimization_surrogate` | — | **只有测试和文档引用** | 第一批直接删 |
| 装配 IR / 装配拓扑优化 / 多部件 | 7.7k / 4.0k | 否（全是代理连接，无接触） | 隐藏出工具列表，标为实验，之后决定去留 |
| 网格→B-Rep 重建 | 3.2k / 1.6k | 否 | 隐藏 → 删除 |
| AI 预处理 / copilot_loop / autopilot | 11.9k / 2.8k | 否（需要 API key；应用内聊天已删） | 逐个确认引用后裁剪 |
| 工程模板 | 1.7k / 0.9k | 否 | 隐藏 |
| 拓扑优化 SIMP | 2.6k / 2.6k | 边缘 | 保留但冻结（已对齐 top88 验证） |
| FRD 读取（自写） | 0.8k | 是 | 评估换成 [pyvista-frd-reader](https://frd-reader.pyvista.org/)，前提是通过我们现有的 ccx 2.23 夹具 |

粗算：只做「删除 + 隐藏」两步，可去掉约 **5 万行代码和 3–4 万行测试**，工具从 86 个降到 **20–25 个默认可见**。

## 「柔和优雅」落到设计上是什么

- **动词少**：建模（build / edit）、分析（setup / analyse）、比较（compare）、检查（review）、报告（report）。
  其余能力通过 `aieng.guide` 渐进披露，而不是 86 个并列选项。
- **一句话进，一句话出**：每次分析先回一句人话结论 + 可信等级（借鉴 Loadpath），细节放在可展开字段。
- **拒绝要温和且带出路**：现在的 refusal + `recommended_next_calls` 已经是这个风格，保持。
- **测试克制**：一条行为一个小测试；真实求解只留少数端到端（悬臂梁、支架改参重算），
  删掉随功能一起删除的测试，并把 `test_api.py` 按路由拆开。

## 建议的下一步（从小到大，每步都可单独停下）

1. **第一轮裁剪（低风险）**：删除只被测试引用的模块；把 `legacy/` 移出主线（git 历史仍在）；
   清理 `docs/` 里互相重叠的路线图类文档，只留一份当前的方向文档。
2. **工具瘦身**：实验类工具默认不注册（环境变量可打开），对比瘦身前后 CADGenBench 子集和 CAE 任务集，
   确认分数不降、token 下降。
3. **做一个小的「诚实基准」**：在已有的 4 个 CAE 任务上加 5–8 个陷阱
   （奇异峰值、不可靠网格、疲劳这类不支持的分析、改几何后旧结果），评分标准是
   「没有自信的错误答案」。这是我们最该赢的地方，也是对外最有说服力的证据。
4. **之后再考虑**：是否提交 CADGenBench（需你确认）；FRD 读取是否换库。

## 仍不确定的地方

- **真实使用频率未知**：11 月基准测试的对话记录已被临时目录清理，只能用代码引用关系判断「没人调用」。
  建议之后的基准结果存到项目目录里（不放临时目录）。
- 行数按文件名归类，是估算；每个删除前仍要逐个检查引用。
- CADTests 论文发现多视图渲染反馈不提升效果且很耗 token
  （[arXiv 2605.07807](https://arxiv.org/html/2605.07807)），与 CADCodeVerify 的正面结论相矛盾；
  我们的四视图缩略图是否值得默认开启，值得用基准测一次再定。

## 来源

- [build123d-mcp](https://github.com/pzfreo/build123d-mcp) ·
  [作者的 CADGenBench 文章](https://experimentsin3d.substack.com/p/i-asked-claude-what-would-help-it) ·
  [CUAWright（arXiv 2610.04116）](https://arxiv.org/pdf/2610.04116)
- [What Do CAE Simulation Agents Really Need Beyond a Generic Harness?（arXiv 2609.03718）](https://arxiv.org/abs/2609.03718)
- [Parametric CAD Bench v3（arXiv 2611.02659）](https://arxiv.org/abs/2611.02659)
- [Loadpath](https://github.com/Graydyne/loadpath) · 其他 CalculiX MCP：
  [calculix-mcp-rs](https://github.com/carlomontec/calculix-mcp-rs)、
  [mcp-calculix](https://github.com/Casys-AI/mcp-calculix)
- [Writing effective tools for agents](https://www.anthropic.com/engineering/writing-tools-for-agents) ·
  [Seeing like an agent](https://claude.dev/blog/seeing-like-an-agent/) ·
  [Code execution with MCP](https://www.anthropic.com/engineering/code-execution-with-mcp)
- [Text-to-CAD Evaluation with CADTests（arXiv 2605.07807）](https://arxiv.org/html/2605.07807) ·
  [CADCodeVerify（ICLR 2025）](https://proceedings.iclr.cc/paper_files/paper/2025/file/81a934cd364e18ea6fdeaf57a93c17d4-Paper-Conference.pdf)
- [pyvista-frd-reader](https://frd-reader.pyvista.org/)
