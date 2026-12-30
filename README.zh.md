<div align="center">

# CAD/CAE Copilot

### 说出你要什么，AI 助手替你完成建模和仿真。

<a href="https://armpro24-blip.github.io/cad-cae-copilot/">
  <img src="docs/assets/images/say-it.zh.gif" width="100%" alt="五句话做出一个 L 形支架：新建、底板加厚、扩孔、加筋、用螺栓固定并施加 800 N 拉力。第六句要求检查：顶部移动 0.101 mm，助手把立板加厚，再查为 0.068 mm，低于 0.08 mm 的上限。"/>
</a>

**[在浏览器里看演示（英文）](https://armpro24-blip.github.io/cad-cae-copilot/)** · [快速开始](#快速开始) · [可以怎么说](docs/prompt-guide.md) · [English](README.md)

</div>

用平常的话说出零件、载荷或要改的地方。Claude Code、Codex、Cursor、Copilot 等支持 MCP 的 AI 助手会用 [build123d](https://github.com/gumyr/build123d) 建模，用 [CalculiX](http://www.calculix.de/) 仿真。你得到的是真实的 STEP 文件和求解结果。建模和仿真在本机运行。云端助手可能会把工具返回的结果传给服务商。

<sub>上图的几何和数字来自[有记录的运行](scripts/bench/demo/README.md)，句子是为演示写的，变形放大了 100 倍。</sub>

## 快速开始

**免安装体验：** [回放支架扩孔（英文）](https://armpro24-blip.github.io/cad-cae-copilot/#operations)。在第二句和第三句之间切换，看四个孔从 9 mm 扩到 11 mm。接下来，在示例滑板或自己的 STEP 上只改一个孔。

**1. 安装 STEP 编辑功能。** 把下面这段话发给助手，安装 `main` 版。试改示例不需要仿真求解器。

```text
请按 https://github.com/armpro24-blip/cad-cae-copilot/blob/main/INSTALL.md 安装 CAD/CAE Copilot。
我只需要修改 STEP。把 [full] 换成 [cad]，去掉 cad-ccx 对应的 --with 选项和参数。
自检和注册时都给 aieng-workbench-mcp 加上 --cad-tool-surface。
自检中 [SKIP] solver 属于正常结果，其他检查照常。重启后用 README 的示例滑板试用，跳过悬臂梁仿真。
```

<details>
<summary>还需要仿真？改用含 CalculiX 的安装方式</summary>

```text
Install the CAD/CAE Copilot MCP server by following
https://github.com/armpro24-blip/cad-cae-copilot/blob/main/INSTALL.md
```

它会装好服务器和 CalculiX 求解器，并连接到你的助手。需要管理员权限的步骤会先问你。你也可以按 [INSTALL.md](INSTALL.md) 自己安装。

</details>

<details>
<summary>已经安装了 alpha.7？</summary>

要在工作台看到第 2 步的 **未保存的方案**（Unsaved proposal） 预览图，请用 `main`。只需打开和测量 STEP 时，也可按 [alpha.7 发布页](https://github.com/armpro24-blip/cad-cae-copilot/releases/tag/v0.1.0-alpha.7) 的安装提示操作。该版不显示预览图，单装两个 `.whl` 文件会缺少 CAD 引擎。

</details>

**2. 试改示例滑板。** 在空文件夹里重启助手，粘贴下面这段话即可。离线使用时，在[示例滑板](https://github.com/armpro24-blip/cad-cae-copilot/blob/3f3007b6537a99b24d40bc0d090818fb254d8855/scripts/bench/agent_ab/everyday_commands/slots/slide.step)页面点击 **Download raw file**，放入该文件夹。

```text
若没有 slide.step，从以下网址下载：
https://raw.githubusercontent.com/armpro24-blip/cad-cae-copilot/3f3007b6537a99b24d40bc0d090818fb254d8855/scripts/bench/agent_ab/everyday_commands/slots/slide.step
不要覆盖文件。检查 slide.step 的 SHA-256，若与下列值不符就停止：
67eb6df56f4a0a25f4ece43035ff521100a36ea0cd0ee6c3b69a64f1f944cac5
将 slide.step 导入新工程，打开工作台。报告实体数量和 X、Y、Z 三个方向的尺寸（毫米）。
只预览把 X=96、Y=22 mm 处的安装通孔扩到直径 8.6 mm。
保持沉孔和其他结构不变。不要保存。
报告前后孔径，检查直径 8.6 mm 的直销能否沿孔轴贯穿整个零件，允许相切。
```

示例滑板是一个 120 × 72 × 8 mm 的实体。小孔从 8 mm 扩到 8.6 mm，沉孔仍为 14 mm。按名义尺寸，直销恰好能通过，没有预留间隙。

可以直接看助手报告的尺寸和通行检查结果。工作台的 **未保存的方案**（Unsaved proposal） 显示预览，三维视图仍是已保存的零件。

**3. 换成自己的 STEP。** 建模在本机运行，但助手的服务商可能收到零件尺寸。不确定能否共享时，请继续用示例。确认后把一份 STEP 副本单独放进新文件夹，在那里重启助手，发给它：

```text
将这个文件夹里唯一的 STEP 文件导入新工程，打开工作台。
告诉我有几个实体，以及 X、Y、Z 三个方向的外形尺寸（毫米）。
不要修改几何或原文件。
```

**同一工程只开一个标签页。** 另一页可以改变助手读到的选区，而当前页仍高亮原来的孔。刷新后请重新点选。

放大零件，点选通孔内壁，看到 **已共享此工程的选择** 后保持选中。在**打开该工程的原聊天**里说明孔的位置，把下面的 **4.4 mm** 换成目标孔径：

```text
预览把选中的通孔扩到直径 4.4 mm。保留已有沉孔和其他结构。
报告前后孔径，检查与新孔径相同的直销能否沿孔轴贯穿整个零件，允许相切。
如果选中的位置不明确，先让我重新点选。不要保存。
```

**换了聊天？** 把要求填进工作台的 **目标**（Goal）栏，点击 **复制任务给 AI**，将包含工程 ID 和选中面的完整任务粘贴到新聊天。

保存前，核对 **未保存的方案** 标记的孔位。

确认要保存时，再告诉助手：“单独验证要保存的改型，不要混入对比代码。验证失败或与预览不一致就停下。通过后再应用到工程里，保留原始 STEP 文件。”

**交给同事复核。** 工程里同时有原始和改后的 STEP 时，选择 **导出 → STEP + 变更清单 (ZIP)**。把压缩包发给同事，里面有已保存的成品 `model.step` 和部分尺寸的对比清单 `model.changes.md`。载荷和仿真结果留在原工程里。装配前还要用模型检查配合：孔口扩大了，里面的台阶仍可能挡住销钉。

<details>
<summary>收到的 STEP 对应哪次仿真？</summary>

向同事索取保留了求解记录的 `.aieng` 工程。把工程副本和单独收到的 STEP 一起交给助手：

> 哪次仿真对应收到的 STEP？不要重新求解。逐次核对 STEP 文件的 SHA-256 与工程中保存的求解记录，列出载荷和约束。若哈希不同，复测关键尺寸，区分已确认的差异与无法确认的部分。说明签收前还缺什么证据。

重新导出可能改变文件哈希。即使哈希完全一致，也只确认了求解用的是这份文件，仍需核对工况和收敛性。

</details>

<details>
<summary>收到 .aieng 工程，想找回上一次修改前的几何？</summary>

撤销历史留在发送方的工作区。可以这样问助手：

> 保留收到的工程不动。找出最后一次修改前一版的 STEP，说明版本匹配的依据。查看最后一次修改记录，若有已保存的求解输入，核对其中的几何版本和 STEP 哈希。无法确认就停下，告诉我该向同事索取什么。确认后导出该版 STEP，只填未用过的文件名，不带目录。核对文件哈希，再用它新建工程并复测改动过的尺寸。

原始 STEP 可能比上一版早好几次修改。重新导入 STEP 只能找回几何。如果还需要当时的载荷或仿真结果，请同事提供当时保存的工程副本。

</details>

<details>
<summary>进阶练习：延长滑板上的两条槽</summary>

**用示例试改：** 在空文件夹中启动助手，粘贴下面的指令。如果助手无法联网，先把 [slide.step](scripts/bench/agent_ab/everyday_commands/slots/slide.step) 下载到这个文件夹。

```text
如果没有 slide.step，请先从这里下载：
https://raw.githubusercontent.com/armpro24-blip/cad-cae-copilot/3f3007b6537a99b24d40bc0d090818fb254d8855/scripts/bench/agent_ab/everyday_commands/slots/slide.step
用它新建工程。预览把两条长圆槽向 +X 方向各加长 14 mm，
保持左端位置、槽宽、圆头和安装孔不变。算上沉孔，改动前后
槽与安装孔之间最薄处分别在哪里、还剩多厚？不要保存改动。
```

最薄处从两条槽的左端移到上方槽的右端与右上沉孔之间，厚度从 **6.97 mm** 降至 **4.76 mm**。[再试试考虑制造公差的情况](scripts/bench/agent_ab/everyday_commands/slots/README.md)。

</details>

<details>
<summary>想试仿真？比较一根梁在两种载荷下的位移</summary>

```text
建一根长 200 mm、宽 20 mm、竖直高度 10 mm 的 6061-T6 实心铝梁。
固定一端，在另一端的整个端面上均布总计 100 N 的向下载荷。
不计自重，求解并告诉我自由端的竖向挠度。
```

请核对建模方案和求解权限。自由端应**向下挠约 2.3 mm**。如果结果约为 0.58 mm，请检查是否把 20 mm 当成了竖直高度。

接着问：

```text
只把总载荷改为 80 N。按 2.0 mm 的挠度限值比较两次结果，告诉我哪次合格。保留两次结果供复核。
```

对照自由端向下的最大挠度：100 N 时约 2.30 mm，超限；80 N 时约 1.84 mm，合格。

</details>

试过自己的零件了？[说说你完成了什么，或卡在哪一步](https://github.com/armpro24-blip/cad-cae-copilot/issues/new?template=try-on-your-part.yml)。反馈会公开，请勿附上文件或保密信息。

## 可以让它做什么

| | 比如这样说 |
| :--- | :--- |
| **建模** | “做一个 L 形支架，120 × 80 × 80 mm，厚 8 mm，开四个 9 mm 的孔。” |
| **修改** | “立板加厚到 12 mm。”“撤销刚才那步。” [试改 STEP 孔距](docs/prompt-guide.md#move-two-holes-on-an-imported-step) |
| **测量 STEP** | “量一下正面两个安装孔的孔径和中心距，不改原文件，也不用建工程。” |
| **[对比两版 STEP](docs/prompt-guide.md#will-the-revised-flange-fit)** | “供应商改过的法兰，还能装上原夹具的六根定位销吗？” |
| **[按约束改型](docs/prompt-guide.md#how-far-can-one-pin-travel-through-both-slots)** | “销能上下各走 4 mm 吗？如果不行，给我行程最大的可行方案。” |
| **[检查装配路径](docs/prompt-guide.md#can-the-ring-reach-the-groove)** | “这个环能从管口套进槽里吗？如果套不进，怎样改去料最少？” |
| **标准件** | “插入一个 M8 螺栓，列出零件清单。” |
| **仿真** | “底面固定，轴端加 25 N·m 扭矩，考虑自重。” |
| **优化** | “找出位移不超过 0.58 mm 的最小厚度。” |
| **交付** | “出一张工程图，写好报告。” |

“底面”“螺栓孔”“加强筋顶面”这样的说法就够了，不用写坐标。如果有两个面都符合，助手会问你指哪一个。更多例子见[说法指南](docs/prompt-guide.md)。

## 指着模型说

工作台在浏览器里显示模型、载荷和结果。底栏一直回答三个问题：算完了吗，结果可信吗，设计合格吗。

<img src="docs/assets/images/workbench.webp" width="100%" alt="工作台里已求解的支架。左侧列出载荷和约束，中间是位移云图，右侧填写交给助手的任务。底栏显示：已求解，结果有保留，1 项要求中 1 项合格。"/>

点一个孔，对助手说“这个改成 13 mm”。工作台会标出变化的面，写明改前和改后的尺寸。只要快照还在，就能在原工作区撤销这次修改。

<table>
  <tr>
    <td width="50%"><img src="docs/assets/images/point.webp" width="100%" alt="支架上的一个螺栓孔被选中，用蓝线标出。"/></td>
    <td width="50%"><img src="docs/assets/images/changed.webp" width="100%" alt="孔变大了。变化的面已着色，提示写着直径从 11 改为 13 mm。"/></td>
  </tr>
  <tr>
    <td align="center">选中一个孔</td>
    <td align="center">看清改了什么</td>
  </tr>
</table>

界面默认英文，可在设置里切换为中文。

## 给它一个目标

> 这块抓手板减重 40%。在 600 N 载荷下，最多移动 0.10 mm。

<table>
  <tr>
    <td width="33%"><img src="demo/before.webp" width="100%" alt="钻有四个吸盘孔和一个中心孔的矩形铝板。"/></td>
    <td width="33%"><img src="demo/after.webp" width="100%" alt="两条斜臂穿过中心，连接对角的吸盘孔。"/></td>
    <td width="33%"><img src="demo/field.webp" width="100%" alt="位移从固定的中心处的零开始增大，在受力较大的臂外缘达到峰值。"/></td>
  </tr>
  <tr>
    <td align="center"><strong>698 g</strong><br>钻孔板</td>
    <td align="center"><strong>399 g</strong><br>安装环保持原厚度</td>
    <td align="center"><strong>0.0841 / 0.0843 mm</strong><br>峰值位移（粗网格 / 细网格）</td>
  </tr>
</table>

计算假设中心安装处为刚性。强度、疲劳和安装处的柔性仍需复核。[查看结果](scripts/bench/agent_ab/step_handover/robot_plate/README.md)，或[下载已求解的工程](https://github.com/armpro24-blip/cad-cae-copilot/raw/refs/heads/main/docs/assets/gripper/carrier.aieng)。

<details>
<summary>限值收紧后还能通过吗？无需重新求解</summary>

让已连接工作台的 Agent 读取下载的工程文件，问它：

```text
在新工程里打开 carrier.aieng，不要重新求解。核对 600 N 载荷和每套网格的峰值位移。两套结果都满足 0.10 mm 的要求吗？如果限值改为 0.0842 mm 呢？
```

**对照答案：** 限值为 0.10 mm 时，两套网格都通过。收紧到 0.0842 mm 后，粗网格通过（0.084089 mm），细网格超限（0.084302 mm）。要按新限值验收，还需检查网格收敛性。

</details>

<details>
<summary>更多案例（英文）</summary>

- [给一个真实 STEP 零件减重 12.5%](scripts/bench/agent_ab/step_handover/README.md)，用一次求解检查答案。
- [三次盲测设计](scripts/bench/agent_ab/step_handover/blind_suite/README.md)，其中一个更轻的零件没有通过收敛检查。
- [立柱的每一侧由哪个载荷决定？](scripts/bench/agent_ab/step_handover/case_trial/README.md)
- [为什么否决更轻的拉伸夹具](scripts/bench/agent_ab/step_handover/pull_fixture/README.md)，以及[一个通过审查的更轻拉杆](scripts/bench/agent_ab/step_handover/edit_control/README.md)。
- [底板改版后，旧衬套还能用吗？](scripts/bench/agent_ab/everyday_commands/bushes/README.md)
- [开口加宽后减轻了 10.7 g，为什么还要保留原方案？](scripts/bench/agent_ab/step_handover/window_plate/README.md)
- [另一位工程师能否只凭工程文件完成复核？](scripts/bench/agent_ab/step_handover/package_audit/README.md)
- [一根悬臂梁，从建模到报告](docs/cad-cae-value-demo.md)

</details>

## 不是只看截图

<img src="docs/assets/images/drawing.webp" width="100%" alt="自动生成的 A3 支架工程图，含三视图、轴测图、尺寸、四个直径 11 mm 通孔的标注和标题栏。图上注明有一个斜面未标尺寸，制造前需要检查。"/>

工程图直接来自模型，模型改了会重新出图，没能标注的尺寸也会写在图上。根据工作流的不同，工程里可以包含：

- 生成的 build123d 源码，尺寸有名称，可以直接修改，
- STEP/STL/GLB 导出，以及 PDF 和 DXF 工程图，
- 网格、求解输入、原始结果和[工程报告（英文）](https://armpro24-blip.github.io/cad-cae-copilot/report.html)，
- 拓扑映射和稳定的 `@face:*` 指针，大多数修改之后，载荷仍作用在原来的面上。

除了看静态渲染图，你还可以从[搬运叉的一页决策（英文）](scripts/bench/agent_ab/transfer_fork/DECISION.md)打开可编辑的 `.aieng` 工程，复核三次求解记录。

轻量多载荷交接包只带几何和检查条件，不含求解结果。详见[交接指南](docs/aieng-package-handoff.md)。

## 结果能信到什么程度

结果供工程评审使用，未经生产认证。

- **旧结果会标出来。** 修改模型后，之前的结果会显示为已过期，直到重新求解。
- **不可靠的结果会提示。** 网格太粗时，结果的可信等级会降低。尖角处的应力峰值会标为不可靠。
- **建议可以撤回。** 8 mm 厚的梁在指定的 100 N 载荷下位移为 0.558 mm，符合要求。额外用倾斜 5° 的 110 N 载荷检查时，位移达到 0.611 mm，超过 0.58 mm 上限。助手撤回建议，选型前需确认实际载荷。
- **求解流程有测试。** CI 会把 CalculiX 的结果与[解析解](aieng/benchmarks/datasets/analytical_fea)比较，检查是否在规定误差内。

**支持：** 线性静力、模态、线性屈曲、稳态传热和单向热应力。

**不支持：** 疲劳和耐久，没有地方输入循环次数或寿命要求。一般装配体使用简化连接，不计算接触和螺栓预紧。三维拓扑优化仍是实验功能；网格转 CAD 最适合平面和圆柱为主的形状。

[结果如何分级](docs/cae-credibility-ladder.md) · [修改如何受控](docs/parametric-edit-governance.md) · [哪些在你的电脑上运行](docs/cad_execution_boundary.md)

## 工作原理

```mermaid
flowchart TB
    you(["你"]) -->|"一句话"| agent["AI 助手"]
    agent -->|"MCP"| tools["CAD/CAE Copilot"]
    tools --> cad["build123d<br/>几何"]
    tools --> cae["Gmsh + CalculiX<br/>仿真"]
    cad --> file[(".aieng 工程")]
    cae --> file
    file --> bench["工作台"]
    bench -->|"你点选的对象"| agent
```

语言模型由你的 AI 助手提供，服务器不需要 API 密钥。各客户端的设置、审批方式，以及[一次批准多次分析](aieng-ui/backend/MCP_SETUP.md#approve-a-bounded-analysis-task)，见[连接 AI 助手](aieng-ui/backend/MCP_SETUP.md)。

## 从源码开发

要修改工作台或服务器时使用。需要 Node.js 和一个名为 `aieng311` 的 conda 环境。重新仿真还需要 [CalculiX](INSTALL.md#3-install-the-calculix-solver-ccx)，查看已有结果不需要。

```bash
git clone https://github.com/armpro24-blip/cad-cae-copilot.git
cd cad-cae-copilot
conda create -n aieng311 python=3.11 -y
conda activate aieng311
python -m pip install -e ./aieng -e "./aieng-ui/backend[cad]"
python scripts/dev.py
```

打开 `http://localhost:5173`。后端运行在 `http://127.0.0.1:8000`，按 Ctrl+C 同时停止两者。Claude Code 通过仓库里的 `.mcp.json` 连接。使用其他环境名时，见 [MCP_SETUP.md](aieng-ui/backend/MCP_SETUP.md)。

<details>
<summary>其他启动方式和测试</summary>

```bash
make dev                                             # macOS、Linux、WSL
.\dev.ps1                                            # Windows PowerShell
BACKEND_PORT=8080 FRONTEND_PORT=3000 make dev        # 使用其他端口
make backend                                         # 只启动后端
make frontend                                        # 只启动工作台
cd aieng-ui/backend && python -m pytest              # 后端测试
```

</details>

## 文档

| | |
| :--- | :--- |
| [说法指南](docs/prompt-guide.md) | 可以直接用的句子，和一份完整的规格示例 |
| [连接 AI 助手](aieng-ui/backend/MCP_SETUP.md) | Claude Code、Codex、Copilot、Cursor 和 Cline 的设置 |
| [AGENTS.md](AGENTS.md) | 给 AI 助手看的指南：工具、规则和流程 |
| [工程场景](docs/canonical_engineering_scenarios.md) | 可复现的案例，含命令和结果 |
| [功能展示](aieng/docs/showcase_gallery.md) | 拓扑优化、网格转 CAD、装配体和设计研究 |
| [全部文档](docs/README.md) | 完整索引 |

`aieng-ui/` 是后端、MCP 服务器和工作台，`aieng/` 是工程文件格式及其检查，`aieng-agent-skills/` 教 AI 助手使用它们。

欢迎贡献。修改如何测试，见 [CONTRIBUTING.md](CONTRIBUTING.md)。
