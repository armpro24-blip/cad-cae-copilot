<div align="center">

# CAD/CAE Copilot

### 把 STEP 文件交给 AI 助手，改零件、做仿真、出图交付。

**自行车曲柄减重后，还能承受骑手的重量吗？**

<a href="https://armpro24-blip.github.io/cad-cae-copilot/">
  <img src="docs/assets/images/crank.zh.webp" width="100%" alt="从 STEP 文件打开一根自行车曲柄，重 219 克。开槽后 170 克，人踩上去 1500 N 时应力达到 667 MPa，超过材料的屈服强度 276 MPa，会永久变形。要求“撑住，但要轻”后给出两种做法：用铣床把两面各铣低 2 mm，185 克，应力 218 MPa；用金属 3D 打印做成空心，166 克，应力 185 MPa，这种材料的屈服强度是 228 MPa。两种都撑住了。"/>
</a>

<sub>松开踏板后，曲柄还能恢复原状吗？红色区域的应力超过了材料的屈服强度，说明那里可能留下永久变形。动画把变形放大了 6 倍。铣削件用 Al 6061-T6，打印件用 AlSi10Mg。[计算记录](scripts/bench/demo/README.md)只覆盖一次踩踏，不能据此判断疲劳寿命。对话为演示编写。</sub>

**[在浏览器里看演示（英文）](https://armpro24-blip.github.io/cad-cae-copilot/)** · [快速开始](#快速开始) · [可以怎么说](docs/prompt-guide.md) · [English](README.md)

</div>

把零件的三维模型（STEP 文件）交给 AI 助手，告诉它哪里要改、哪里固定、要承受多大的力。你可以拿回改好的模型、工程图和仿真报告。

Claude Code、Codex、Cursor 和 Copilot 等助手通过 MCP 调用本机工具：[build123d](https://github.com/gumyr/build123d) 负责建模，[CalculiX](http://www.calculix.de/) 负责仿真。云端助手可能会把工具返回的结果传给服务商。

**收到供应商的新版本？** 让助手对比两版 STEP，标出哪些孔改了、哪些零件只是移动了。也可以把装配体拆成单件 STEP、数量表和装配位置清单。[交付示例](docs/prompt-guide.md#work-with-supplier-files)中的格式转换需[完整安装](INSTALL.md)。

## 快速开始

把旧版和新版 STEP 的副本放在同一文件夹，分别命名为 A.step 和 B.step。把这句话发给能使用本地工具的助手：

> 按 https://github.com/armpro24-blip/cad-cae-copilot/blob/main/INSTALL.md 的 First STEP job 设置 CAD/CAE Copilot，对比 A.step 和 B.step，检查装配干涉，给我一份可以转发的 HTML 报告并说明能否接收新版。

首次运行会下载依赖。此项检查无需注册服务或重启助手。若文件保密，请先确认助手的数据处理方式。

**电机改版后，轴还能穿过外壳吗？**

<img src="docs/assets/images/motor.zh.webp" width="100%" alt="两版电机外形尺寸相同。新版的轴向右偏了 1 毫米，碰到两侧外壳。助手在报告里标出了两处干涉。"/>

<sub>两版电机外形尺寸一样。我们在 [Adafruit 3777 电机](https://github.com/adafruit/Adafruit_CAD_Parts/tree/0be074c1c4855bdb660f1d18809d5897756d6f3c/3777%20TT%20Motor) 的副本里把轴右移了 1 毫米。红色标出轴与两半外壳重叠的位置，这就是装配干涉。把报告发给供应商，对方用浏览器就能看。[模型许可](docs/assets/images/motor-LICENSE.txt)</sub>

<details>
<summary>手边没有 STEP？用公开滑板试改孔径</summary>

**试改示例滑板。** 按 [First STEP job](INSTALL.md#first-step-job) 设置后，在空文件夹里发给助手：离线使用时，在[示例滑板](https://github.com/armpro24-blip/cad-cae-copilot/blob/3f3007b6537a99b24d40bc0d090818fb254d8855/scripts/bench/agent_ab/everyday_commands/slots/slide.step)页面点击 **Download raw file**，放入该文件夹。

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

可以直接看助手报告的尺寸和通行检查结果。工作台的 **未保存的方案**（Unsaved proposal）显示预览，三维视图仍是已保存的零件。

</details>

试过了吗？[告诉我们完成了什么，或卡在哪一步](https://github.com/armpro24-blip/cad-cae-copilot/issues/new?template=try-on-your-part.yml)。反馈会公开，请勿附上文件或保密信息。

[工作台练习](docs/exercises.md#中文) · [仿真安装](INSTALL.md) · [完整文档](docs/README.md) · [参与贡献](CONTRIBUTING.md)

## 工程演示 · 点击播放（每段 14 秒）

| [从三视图重建零件](docs/assets/images/drawing-demo.zh.webp) | [拆件发给供应商](docs/assets/images/parts-demo.zh.webp) | [换软件，结果差多少？](docs/assets/images/transfer-demo.zh.webp) |
| :---: | :---: | :---: |
| [![从三视图重建零件](docs/assets/images/drawing-demo.png)](docs/assets/images/drawing-demo.zh.webp) | [![拆件发给供应商](docs/assets/images/parts-demo.png)](docs/assets/images/parts-demo.zh.webp) | [![换软件，结果差多少？](docs/assets/images/transfer-demo.png)](docs/assets/images/transfer-demo.zh.webp) |
| 改孔距，再出图 | 10 件只发 4 份文件 | 对比钢杆伸长量 |

<details>
<summary>案例条件与实测结果</summary>

- [三视图](docs/three-view.md)：从工作台标注完整的 DXF 重建 100 × 50 × 12 mm 安装板。两个直径 10 mm 的通孔各外移 5 mm。用新图再重建，孔距为 50 mm。这里只核对安装板，不代表已验证整台电机。
- [拆件](docs/software_handoff_research.md)：一块底板、一块盖板、四个套筒、四根销。重新打开全部四份 STEP，各自体积与原件一致。爆炸图用于说明装配关系。
- [换软件复算](docs/software_handoff_research.md#convert-a-file)：把钢杆左端固定，向右拉 1,000 N。先用 CalculiX 计算，再转成 Nastran 文件交给 MYSTRAN 复算。右端同一点（节点 17）的轴向位移分别为 1.952827 和 1.962887 微米，相差 0.52%。这个差值只适用于本例：钢杆 40 × 10 × 10 mm，网格含 4 个六面体单元，右端 4 个节点各受 250 N。

</details>

## 不是只看截图

[跨软件转换与核对清单](docs/software_handoff_research.md#convert-a-file) · [三视图重建：可编辑参数与 STEP](docs/three-view.md)

根据工作流的不同，工程里可以包含：

- 生成的 build123d 源码，尺寸有名称，可以直接修改，
- STEP/STL/GLB 导出，以及 PDF 和 DXF 工程图，
- 网格、求解输入、原始结果和[工程报告（英文）](https://armpro24-blip.github.io/cad-cae-copilot/report.html)，
- 拓扑映射和稳定的 `@face:*` 指针，大多数修改之后，载荷仍作用在原来的面上。

除了看静态渲染图，你还可以从[搬运叉的一页决策（英文）](scripts/bench/agent_ab/transfer_fork/DECISION.md)打开可编辑的 `.aieng` 工程，复核三次求解记录。

把多种载荷下的分析交给同事时，默认导出包只含模型和分析条件。如果对方要直接查看云图，请一并导出一次已保存的求解结果。详见[交接指南](docs/aieng-package-handoff.md)。

<details>
<summary>接入 text-to-cad 的仿真结果</summary>

使用装有 CAD 依赖的工作台 Python 环境，与工作台共用工程目录。把可信的 text-to-cad 命令 `cad` 加入 PATH。在 `bracket.step` 和 `bracket.json` 所在目录运行 `python -m app.text_to_cad_import bracket --solve`，输出目录 `bracket` 必须尚未创建。已有 `bracket/ccx.inp` 和 `bracket/result.vtu` 时，去掉 `--solve` 即可导入。

打开返回的工程，点选一个面，告诉本地 Agent 想怎么改。让它读取 `aieng.agent_context`，另存模型和工况，重新识别受力面与固定面。用原工程 ID 运行 `python -m app.text_to_cad_import revised --solve --previous PROJECT_ID`，在新工程的 **Compare** 查看差异。

已测 text-to-cad 0.11.31 的单实体线静力工况：一个固定平面、一个受力平面，显式指定弹性参数、屈服强度和网格尺寸。峰值取自 VTU 角节点。比较前请核对载荷、约束、材料和网格是否可比。

</details>

## 结果能信到什么程度

结果供工程评审使用，未经生产认证。

[结果如何分级](docs/cae-credibility-ladder.md) · [修改如何受控](docs/parametric-edit-governance.md) · [哪些在你的电脑上运行](docs/cad_execution_boundary.md)

语言模型由你的 AI 助手提供，服务器不需要 API 密钥。各客户端的设置、审批方式，以及[一次批准多次分析](aieng-ui/backend/MCP_SETUP.md#approve-a-bounded-analysis-task)，见[连接 AI 助手](aieng-ui/backend/MCP_SETUP.md)。

## 从源码开发

<details>

<summary>开发环境</summary>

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

</details>
