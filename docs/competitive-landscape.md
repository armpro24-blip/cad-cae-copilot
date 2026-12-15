# 同类产品对比与提升路线（2026-12-15）

> 依据：本仓库的基准记录（[`TRAPS.md`](../scripts/bench/agent_ab/TRAPS.md)、
> [同行调研 11-05](peer-research-and-feedback-efficiency-2026-11-05.md)、
> [朴素基线对比 09-07](naive-baseline-comparison-2026-09-07.md)）和 2026-12-15 的网上公开资料。
> 竞品的数字都是项目或厂商自报，我们没有亲自运行过任何竞品。

## 一句话结论

**在「开源、由 agent 驱动的 CAD + CAE 工具」这个小类里，我们处在第一梯队，而且是少数既能生成参数化 CAD、又能在同一个闭环里做有限元分析的项目。**
放到整个市场里看，我们仍是早期开源项目：
- 物理范围落后于最接近的同类 Loadpath，更远落后于商业平台；
- 没有任何正式的外部基准成绩（Hephaestus-CCX 只做过一次非正式试点，见下文）；
- 没有已知的外部用户。

最值得走的路，是把「生成 → 分析 → 修改 → 重算 → 对比」这条别人没有的闭环做深，并用外部基准证明它。不要去和 Loadpath、SimScale 比物理广度。

## 谁是同类，比较是否公平

市场上的产品分三类，解决的问题不同，只有第一类可以直接比：

1. **开源、给 agent 用的 CAD/CAE 工具（直接可比）**：Loadpath、Materials-MCP、mcp-calculix、calculix-mcp-rs、build123d-mcp、FreeCAD-MCP。
2. **商业平台里的 agent（同一个问题，但规模不同）**：
   - SimScale Engineering AI
   - Neural Concept MCP Bridge
   - Ansys 2026 R1 的 agent 功能
   - Zoo Design Studio 的 Zookeeper
3. **代理模型/预测类（不是同一个问题）**：Ansys SimAI、Simcenter PhysicsAI、Neural Concept 代理模型。它们用历史仿真数据预测新设计，不替代求解，这里只作背景。

## 对比表（第一、二类）

| 产品 | 生成 CAD | CAE 物理范围 | agent 接口 | 可信度机制 | 界面与交付物 | 外部证据 | 状态与采用 |
|---|---|---|---|---|---|---|---|
| **我们**（cad-cae-copilot） | 能：build123d 参数化，可按命名常量改尺寸，返回修改前后差异，同一拓扑内面 id 保持稳定 | 线性静力、模态、线性屈曲、稳态热、单向热应力（CalculiX） | MCP，默认 76 个工具，核心 5 个 | 可信等级、网格可信度、奇异峰值标记、旧网格/旧 deck 拒绝、前后两次运行对比 | Web 查看器（场、载荷、网格叠加），HTML 报告，Docker | 解析解基准集、真实 CalculiX 的 CI 门禁；陷阱基准 76 次，两组都没有自信的错误答案 | MIT，109 星、23 fork、4 位贡献者，2026-05 创建 |
| **Loadpath** | 不能：只导入 STEP | 静力（含塑性、大变形）、接触、螺栓预紧、摩擦、疲劳（Goodman/Miner）、稳态与瞬态热（含辐射）、模态、屈曲 | MCP，25 个工具 | 一句话结论 + 可信/有保留/不可信；检查力平衡、峰值收敛，识别奇异点并排除出结论；可配置公司标准 | 桌面应用 + 浏览器版，报告可导出 HTML/PDF/Word | 74/74 验证算例；60 题 agent 基准（11 个陷阱），自信错误 0 | 预发布，2 星，MIT/Apache |
| **Materials-MCP** | 能：模板 + 脚本 | 仅线性静力 | MCP，3 个工具 | 通过/不通过，人工看预览后再求解 | 无界面 | 未报告 | AGPL，0 星 |
| **mcp-calculix**、**calculix-mcp-rs** | 不能 | 线性静力，或用户已有的 CalculiX 模型 | MCP | 物理量必须显式给出（前者）；收敛诊断（后者） | 无 | 未报告 | MIT |
| **build123d-mcp** | 能：渲染、测量、孔识别、STEP 对比 | 无 | MCP | 打印性/配合检查 | 预览图 | 自报 CADGenBench 0.360 → 0.457 | Apache，200 星 |
| **FreeCAD-MCP** | 通过 FreeCAD | CalculiX + OpenFOAM/FluidX3D | MCP，约 60 个工具 | 未说明 | FreeCAD | 未报告 | — |
| **SimScale Engineering AI** | 不能：只用导入的 CAD 或 Onshape 配置 | CFD、FEA、热、电磁、多物理场（云端） | 平台内 agent、Onshape 应用、MCP、API | 按验收准则复核候选方案，支持网格敏感性研究，由工程师签字 | 完整商业平台 | 厂商自报验证算例 | 社区版免费并含额度；自称 90 万工程师用户 |
| **Neural Concept MCP Bridge** | 驱动 CATIA/NX | 驱动 ANSA、HyperMesh、Abaqus | MCP | 工程师审核 | 企业环境 | 客户案例（自报） | 仅面向现有企业客户 |
| **Zoo Zookeeper** | 能：自有内核 + KCL 语言 | 无 | 内置 agent + Zoo-MCP | 质量属性、视觉快照 | 完整 CAD 应用 | — | 商业，有免费层 |

## 按维度的定位（公平评级）

| 维度 | 我们的水平 | 同类最好 | 依据 |
|---|---|---|---|
| **CAD 生成与编辑** | 强 | build123d-mcp（检查工具更多）、Zoo（完整应用） | 参数化编辑、修改前后差异、同一拓扑内面 id 稳定是我们的长处；但没有 CADGenBench 成绩，无法量化 |
| **CAD ↔ CAE 闭环** | **领先** | 几乎没有对手：Materials-MCP 只有静力加 3 个工具；Loadpath、SimScale 都不生成几何 | 改尺寸 → 重算 → 前后对比，加上旧结果守卫，是我们独有的组合 |
| **物理范围** | 中下 | Loadpath（开源）；SimScale、Ansys（商业） | 我们没有接触、塑性、疲劳、瞬态和 CFD |
| **可信度** | 与 Loadpath 同一水平 | Loadpath 的验证集更大，结论表达更完整 | 两边都识别奇异点、给可信等级，陷阱基准都是 0 个自信错误。我们的基准还显示，原生 agent 同样没出错：可信度机制让结论可复查，并不让答案更准 |
| **agent 使用成本** | 中 | Loadpath 25 个工具，Materials-MCP 3 个 | 我们默认 76 个工具。有方向性迹象：同一模型下，工作台组比原生组更便宜、更快（Haiku 每次 $0.016 对 $0.042，每格 2 次） |
| **产品打包与界面** | 中 | Loadpath（桌面安装包、PDF/Word 报告）；商业平台 | 我们有 Web 查看器和 Docker，但安装依赖 conda 和单独的 CalculiX 环境 |
| **外部证据与采用** | 弱 | build123d-mcp（200 星，有榜单成绩）；SimScale（用户量） | 109 星在开源同类里居中偏上；没有外部基准成绩，没有已知外部用户 |

## 我们的优点

1. **唯一完整的开源「生成 + 分析」闭环。** 在同一个包里，可以从一句话生成参数化几何、做分析、按名字改尺寸、重新求解并对比前后结果。Loadpath 和 SimScale 都要求先有 CAD。
2. **对修改后的过期结果有防护，这在同类里少见。** 旧网格和旧 deck 会被拒绝。面 id 在同一拓扑内保持稳定；改变拓扑的编辑之后需要重新绑定，载荷可以按原来的文字描述重新绑定到移动后的面，旧的 `@face:` id 不能直接沿用。修改尺寸后用过期结果报数，是迭代设计里最典型的错误。
3. **可复查的工程记录。** 每次运行有自己的目录、生成它的几何版本、绑定了哪些面，以及前后对比。原生 agent 只留下临时脚本。
4. **工程纪律。** 七轮裁剪之后代码更集中；真实 CalculiX 进入 CI；陷阱基准、A/B 对照和评审规则都公开记录，结论也写得克制。

## 缺什么（按影响排序）

1. **外部可比的证据。** 我们没有提交过 CADGenBench。近半年出现的 CAD+CAE 基准里，只有 Hephaestus-CCX 做过一次非正式试点（3 题、4 轮，协议有一处改动，所以不能和论文成绩直接比较，见 [`HCCX.md`](../scripts/bench/agent_ab/HCCX.md)），其余都没跑：
   - Hephaestus-CCX：50 题，需求判定和我们的验收准则同构；
   - CADEngBench：在 CalculiX 中做匹配的有限元对比；
   - CADAgentBench：200 题，含结构设计优化。

   没有这些，「我们在第一梯队」只是我们自己的判断。
2. **证明闭环的价值。** 76 次陷阱试验只证明了「不更差」。闭环、旧结果守卫、可复查记录这些价值，目前没有数据支持（方向文档里的可复查性基准还没做）。
3. **物理范围。** 用户问到螺栓连接、接触、疲劳、瞬态时，我们只能拒绝。Loadpath 已经覆盖这些。
4. **从已有 CAD 开始的路径。** 工程师多数时候是拿现成零件来问。SimScale 和 Loadpath 都从 STEP 或 Onshape 开始。我们有 STEP 导入（`aieng.convert`），但闭环和基准都围绕自己生成的几何做，STEP 输入加分析这条路没有经过同等强度的测试。
5. **交付物和上手门槛。**
   - 交付物：没有 PDF/Word 报告，也没有公司标准文件（例如统一的最小安全系数）。
   - 安装：需要 conda 加单独的 CalculiX 环境，Docker 是唯一的一键路径。
   - 工具数：默认 76 个，仍然偏多。
6. **用户。** 没有已知外部用户和案例，所以无法知道实际需求排在哪。

## 提升的三条路

| 路线 | 做什么 | 代价 | 差异化 | 建议 |
|---|---|---|---|---|
| **A. 把闭环做深并拿外部证据** | 跑一个 CAD+CAE 外部基准，优先 Hephaestus-CCX（需求判定与我们同构）；做可复查性基准；把「改 → 重算 → 对比 → 报告」打磨成一条命令也能完成的体验 | 中：主要是基准接入和跑分费用 | 高：别人没有这条闭环 | **先做** |
| **B. 补物理广度** | 接触、螺栓预紧、塑性、疲劳、瞬态热 | 高：CalculiX 支持这些，但每加一种都要配套验证算例和诚实边界 | 低：Loadpath 已经领先，商业平台更远 | 暂缓，有用户需求再挑一项 |
| **C. 从已有 CAD 开始** | 验证并补强「导入 STEP → 自然语言设置 → 分析 → 报告」，加 PDF 报告和标准文件 | 中 | 低到中：SimScale、Loadpath 都在做。我们的长项（按命名常量改尺寸）对导入件不适用，因为导入的 STEP 没有可编辑的 build123d 源码 | A 之后做 |

另有一个值得考虑的低成本方向：**与 Loadpath 互补，而不是正面竞争。** 我们擅长生成和修改几何，它擅长广泛的物理和结论表达。比如导出 STEP 和载荷设置，交给它做接触或疲劳检查。这需要先确认它的输入格式和许可是否允许这样衔接，目前只是设想。

### 建议的下一步（每步都可单独停下，都有可检验的结果）

1. **Hephaestus-CCX 接入**：已在 2026-12-15 做了 3 题试点，工作台组和原生组成绩相同；agent 手里有 shell 时，没有从工作台得到更好或更省的结果。结果和协议见 [`HCCX.md`](../scripts/bench/agent_ab/HCCX.md)。
2. **可复查性基准**（方向文档已确认的第二项）：设计 3–4 个「接手」任务，比较两组留下的记录能否让第二个 agent 答对。
3. **CADGenBench 提交**：衡量 CAD 编写这一半。提交前需要你确认。
4. 视前两步结果，再决定是做路线 C，还是从路线 B 里挑一项。

## 不确定的地方

- 竞品的数字都是自报。Loadpath 的「0 个自信错误」来自它自己的 60 道题，和我们的陷阱题不是同一套，不能直接比较高低。
- 星数和功能状态截至 2026-12-15。Loadpath、Materials-MCP 都还在快速变化。
- 我们没有找到 SimScale 或 Ansys agent 在可信度上的公开细节，所以对它们的可信度评级只是「未知」，不是「弱」。
- 「第一梯队」是按上面列出的同类判断的。可能还有我们没搜到的项目。

附：[`next-direction.md`](next-direction.md) 的「进度」一节还写着第六轮「进行中」，实际上第六、七轮都已合并（#587、#589）。下次改那份文档时一并更新。

## 来源

- [Loadpath](https://github.com/Graydyne/loadpath) · [Materials-MCP](https://github.com/weiihengg/Materials-MCP) ·
  [mcp-calculix](https://github.com/superWorldSavior/mcp-calculix) · [calculix-mcp-rs](https://github.com/carlomontec/calculix-mcp-rs) ·
  [build123d-mcp](https://github.com/pzfreo/build123d-mcp) · [FreeCAD-MCP](https://github.com/sandraschi/freecad-mcp) ·
  [awesome-ai-cae](https://github.com/kimimgo/awesome-ai-cae)
- [SimScale Engineering AI](https://www.simscale.com/product/engineering-ai/) ·
  [SimScale 在 Onshape 发布 agent](https://www.simscale.com/press/simscale-launches-engineering-ai-agent-for-onshape/) ·
  [Neural Concept MCP Bridge](https://siliconangle.com/2026/10/19/neural-concept-launches-mcp-to-help-ai-agents-operate-commercial-cad-tools/) ·
  [Ansys 2026 R1](https://news.synopsys.com/2026-03-11-Synopsys-Launches-Ansys-2026-R1-to-Re-Engineer-Engineering-with-Joint-Solutions-and-AI-Powered-Products) ·
  [Zoo Zookeeper](https://docs.zoo.dev/research/zookeeper) ·
  [AI 仿真工具综述（CoLab）](https://www.colabsoftware.com/guides/ai-powered-simulation-tools-smarter-faster-design-validation)
- 基准：[CADGenBench](https://github.com/huggingface/cadgenbench) ·
  [Hephaestus-CCX（arXiv 2605.17448）](https://arxiv.org/abs/2605.17448) ·
  [CADEngBench（arXiv 2608.09296）](https://arxiv.org/abs/2608.09296) ·
  [CADAgentBench（arXiv 2612.06015）](https://arxiv.org/abs/2612.06015) ·
  [FEABench（arXiv 2504.06260）](https://arxiv.org/abs/2504.06260)
