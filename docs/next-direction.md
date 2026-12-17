# 下一步方向：做精，不做多（2026-12-13 初稿，12-14 按基准结果修订，12-15 补 H-CCX 结果，12-17 更新进度）

> 12-13 版里的裁剪已经大部分做完（见「进度」）。12-14 的基准结果推翻了其中一条判断：
> 「分析结果更可信」不是我们已经证明的优势。修订后的定位（「一句话结论」「修订后的方向」）已于 2026-12-14 确认；
> 「建议的下一步」里的两项基准仍需逐项决定。12-15 的外部基准（H-CCX）进一步说明：
> 有 shell 的强模型用不用工作台，分数和成本都差不多。

## 一句话结论（修订）

**把定位从「答案更可信」改成「分析过程可追溯、可复查，而且更省」**：
工程师一句话改模型、重算，拿到的不只是一个数，而是一份别人能打开、能复查、能前后对比的工程记录
（几何、设置、网格、每次运行、前后对比、报告）。
答案本身，现在的强模型不靠工作台也大多能算对；我们要证明的是**记录的价值**和**执行成本**，而不是准确度。
不在这条线上的功能，照旧先隐藏，再删除。

## 基准告诉了我们什么（2026-12-14）

详细数据见 [`scripts/bench/agent_ab/TRAPS.md`](../scripts/bench/agent_ab/TRAPS.md)。

1. **可靠性：没有测出差别。** 陷阱基准 v1 + v2，Sonnet 5.5 和 Haiku 5.5，工作台组对比
   只有 shell + gmsh + CalculiX 的原生组，共 76 次试验：两组都没有被判为自信的错误答案。
   注意 v1 只评结论字段，不看说明文字：一次原生疲劳回答在说明里把应力写成约 6 MPa（实为 60 MPa），
   并称寿命「实际上无限」，仍按结论记为正确。v2 起改由评委读全文，这类问题才会被计入。
   原生 agent 不经提醒就会选二阶单元、换算单位、把细长柱判为屈曲、改几何后重算、指出尖角处应力奇异。
   这只说明这些试验没测出差别，不排除更难的问题上有；但「单零件线性分析答案更准」不能再当卖点。
   这和 [arXiv 2609.03718](https://arxiv.org/abs/2609.03718)「通用 harness + 执行反馈就够」的结论一致。
2. **看到了、但还不能算数的差别**（样本很小：Haiku 两组每题各 2 次；
   Sonnet v2 原生组每题 2 次（对照题和追问题各 1 次），工作台组每题只有 1 次）：
   - **成本和用时**：Haiku 下工作台组每次 $0.016，原生组 $0.042，用时约一半；
     Sonnet 下需要真做有限元的题工作台组更便宜，能手算的题原生组更便宜。
   - **回答方式**：工作台组会引用自己的信号（网格可信度、奇异峰值标记、run id）；
     L 支架尖角题上工作台组都答「无法确认」，原生 Haiku 两次直接答「不够 2」（偏保守，不算错）。
   - **留下的东西**：工作台组留下项目包和 `run_001` / `run_002`，能打开、能对比；
     原生组留下临时目录里的脚本，没有结构。这一点目前没有任何量化数据。
3. 原「下一步第 3 条：诚实基准是我们最该赢的地方」——在单零件线性分析上没有赢面，**撤回**。
4. **外部基准 Hephaestus-CCX（2026-12-15，5 轮，共约 $4.5）**：3 道真实规范题（螺栓连接、钢柱、假肢立柱），
   Sonnet 5.5，工作台组对比原生组，详见 [`scripts/bench/agent_ab/HCCX.md`](../scripts/bench/agent_ab/HCCX.md)。
   - 有 shell 的 agent 不把有限元列为交付物就不跑；列为交付物后，两组都在 shell 里写 gmsh + CalculiX 脚本，分数相同。
   - 新增 `cae.analyze_step`（STEP 进、结论出）后，载荷能用一个力表达的题，agent 会主动用它、一次成功，成本与原生组相当；
     组合载荷的题退回 shell。之后加了「一个工况多个力」，第 5 轮里 agent 一次调用就传入两个力并求解成功，
     但那一轮被用量上限截断，分数还不能算。
   - **结论**：这几轮（一个模型、每组每题一次）没有测出工作台对有 shell 的强模型
     在答案质量或成本上的优势；样本太小，不能推广到强模型整体。预期价值在两处：**没有 shell 的环境**
     （只能调 MCP 工具的客户端、受限的企业环境），以及**留下可复查的记录**。后者仍未量化（见下一步第 2 条）。

## 修订后的方向（已确认）

1. **定位：可追溯的分析记录 + 更省的执行。** 对外的证据改成两项能测的东西：
   - **成本 / 用时**：同样的任务、同样的模型，工作台组对比原生组，每格至少 5 次，以真做有限元的题为主。
   - **可复查性**：只给第二个 agent（或一个人）看两组留下的东西，让它回答
     「这个数怎么来的、改了什么、前后差多少、能不能信」，比较两组答对的比例。
     这是工作台在结构上应有的优势，但目前没有数据，需要先测再说。
2. **可信等级保留，但换个理由。** 它不会让答案更对，但让记录可复查：网格是否可靠、峰值是否奇异、
   结果是否已过期，都写在记录里。展示要一眼看懂（Loadpath 的「一句话结论 + 可信等级」仍值得学）。
3. **继续做减法**：原则不变，见下文「柔和优雅」。

## 进度（截至 2026-12-17）

- **已合并**：第一到第五轮裁剪（#580–#584）。默认工具 98 → 76 个；删除了 `legacy/`、FreeCAD 预览、
  VS Code 扩展、`.devcontainer`、应用内聊天残留、Copilot Loop（约 3,100 行）和前端 63 个从未调用的接口。
  真实 CalculiX 端到端测试全部通过。
- **已合并**：诚实基准 v1（#585）和 v2（#586），结果见上。
- **已合并**：第六轮（#587，删除意图规划器层）和第七轮（#589，删除只剩 REST 的接口）。
- **已合并**：`cae.analyze_step`（#590；同时修了 STEP 导入不提取拓扑、平面法向读成平面轴向两个缺陷，
  默认工具现为 77 个）和 H-CCX 适配器（#591）。
- **已合并**：`cae.setup_static` / `cae.analyze_step` 支持一个工况多个力（同一面上的力按矢量合成，#593）；
  奇异峰值判断扩展到「距全固定面一个单元以内」，并按产生该结果的那次求解的记录来判断（#592）；
  H-CCX 第 5 轮记录（#594）；README 开头改为强调可信度，Quick start 改为四步 Docker 流程（#595）。
- **已合并**：`test_analyze_step.py`（STEP 悬臂梁一次调用对梁理论 5 % 以内、固定端峰值判为奇异）
  加入真实 CalculiX 的 CI 检查（#596）。
- **已合并**：H-CCX 第 6 轮（补测 038、090，#597）。agent 一次调用传入两个力；但 090 的 "top" 被绑定到
  孔底面（z = 30）而不是顶面（z = 366），结果近乎刚体且没有任何提示。原因是 STEP 导入的拓扑
  没有 `center`，「最大面 vs 最外面」的拒绝从未触发；已修复（改读包围盒中点，位置未知时拒绝）。
  另把 12.5k 行的 `test_api.py` 按主题拆成 9 个文件，393 个测试结果逐一相同（#598）。
- **本次**：`cae.analyze_step` 的两处拒绝提前（038 第 6 轮）：材料字典里找不到弹性模量时，
  在写入 setup 和划网格之前就拒绝并列出可用键名（STEP 此时已导入）；同一项目带同一 STEP 重试时
  复用那次导入，但只在它仍是网格器会读的几何、且拓扑来自真实 OCC 解析时；导入后几何被改过、
  换了另一个 STEP 或只有占位拓扑都会拒绝（覆盖会丢掉该项目已有的求解）。
- **暂缓**：奇异判断的三个少见情形（手写 setup 中多个约束共用一个面、映射与约束不一致、
  覆盖重生成求解输入后仍保留旧结果），已在 #592 的评审中说明。
- **未做**：FRD 读取是否换成
  [pyvista-frd-reader](https://frd-reader.pyvista.org/)；四视图缩略图是否默认开启；
  是否提交 CADGenBench（需确认）。

## 「柔和优雅」落到设计上是什么

- **动词少**：建模（build / edit）、分析（setup / analyse）、比较（compare）、检查（review）、报告（report）。
  其余能力通过 `aieng.guide` 渐进披露，而不是几十个并列选项。
- **一句话进，一句话出**：每次分析先回一句人话结论 + 可信等级，细节放在可展开字段。
- **拒绝要温和且带出路**：现在的 refusal + `recommended_next_calls` 已经是这个风格，保持。
- **测试克制**：一条行为一个小测试；真实求解只留少数端到端（悬臂梁、支架改参重算），
  删掉随功能一起删除的测试（`test_api.py` 已按主题拆开）。

## 建议的下一步（从小到大，每步都可单独停下）

1. **成本基准**：用现有 v2 的有限元题，两组 × 两个模型 × 每格 5 次，约 $10–15。
   回答「同样的模型，用工作台是不是更省、更快」。
2. **可复查性基准**：设计 3–4 个「接手」任务（例如：「上一位同事把板厚从 8 改到 12，结论是什么、可信吗？」），
   两组（工作台组、原生组）各自先完成同样的任务；再让第二个 agent 分别只看其中一组留下的东西作答，
   按事实核对评分，两组分开计分、在同样的任务上比较。回答「工作台留下的记录是否更有用」。

## 仍不确定的地方

- **真实使用频率未知**：11 月的基准对话记录已被临时目录清理，只能用代码引用关系判断「没人调用」。
  之后的基准结果应存到项目目录里。
- **更难的问题上是否有可靠性差别**：H-CCX 覆盖了导入零件和组合载荷，但只有 3 题、每格 1 次；
  装配没测过；工作台本身也不支持接触、预紧和疲劳，螺栓连接这类题两组都只能部分作答（034 两组都是 3/6）。
- CADTests 论文发现多视图渲染反馈不提升效果且很耗 token
  （[arXiv 2605.07807](https://arxiv.org/html/2605.07807)），与 CADCodeVerify 的正面结论相矛盾；
  四视图缩略图是否值得默认开启，值得用基准测一次再定。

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
- 本仓库基准：[`scripts/bench/agent_ab/TRAPS.md`](../scripts/bench/agent_ab/TRAPS.md) ·
  [`scripts/bench/agent_ab/HCCX.md`](../scripts/bench/agent_ab/HCCX.md) ·
  [Hephaestus-CCX](https://github.com/guijinSON/Hephaestus-CCX)
