<div align="center">

# CAD/CAE Copilot

用一句话从零设计零件，或打开已有模型。让 AI 助手建模、改尺寸、检查装配干涉，再模拟零件受力后的变形。

[快速开始](#快速开始) · [工程案例](#工程案例) · [交付文件](#不是只看截图) · [English](README.md)

</div>

**“把这根自行车曲柄做轻一点，还要能承受 1,500 N 的踩踏力。”**

<a href="https://armpro24-blip.github.io/cad-cae-copilot/">
  <img src="docs/assets/images/crank.zh.webp" width="100%" alt="从 STEP 文件打开一根自行车曲柄，重 219 克。开槽后 170 克，人踩上去 1500 N 时应力达到 667 MPa，超过材料的屈服强度 276 MPa，会永久变形。要求“撑住，但要轻”后给出两种做法：用铣床把两面各铣低 2 mm，185 克，应力 218 MPa；用金属 3D 打印做成空心，166 克，应力 185 MPa，这种材料的屈服强度是 228 MPa。两种都撑住了。"/>
</a>

原件重 219 克。开槽后只剩 170 克，但踩下去可能留下永久变形。换成 185 克的铣削方案，计算应力低于材料的屈服强度。[在浏览器里对比方案（英文）](https://armpro24-blip.github.io/cad-cae-copilot/)

<details><summary>曲柄的材料与验证范围</summary>

红色表示应力超过屈服强度。画面将变形放大了 6 倍。铣削件用 Al 6061-T6，打印件用 AlSi10Mg。这里只检查了单次踩踏，无法据此判断疲劳寿命。对话为演示编写。[查看计算记录](scripts/bench/demo/README.md)
</details>

## 快速开始

**从想法开始。** 不需要先准备模型。让 AI 助手按[交互式建模指南](INSTALL.md#interactive-cad-and-the-sample-plate)连接建模工具，然后告诉它零件要做什么。例如：

> 设计一个铝制传感器支架。用两个相同的支座托住一块横板，支座之间至少留出 94 mm，板下净高至少 30 mm。沿板的长度方向，在中央开两个直径 4.5 mm、中心距 20 mm 的通孔。给我看模型和标好尺寸的图。

看过第一版，再试着微调：

> 把两个传感器孔的中心距改成 32 mm，整组孔保持居中，两个支座都别动。另存一版，把横板导出为 STEP 文件。

**已经有两版模型？** 可以直接比较，无需先连接建模工具。

把新旧两版三维模型（STEP 文件）的副本放在同一文件夹，旧版命名为 `A.step`，新版命名为 `B.step`。让能访问该文件夹的 AI 助手执行下面的指令：

> 按 https://github.com/armpro24-blip/cad-cae-copilot/blob/main/INSTALL.md 的 First STEP job 设置 CAD/CAE Copilot，对比 A.step 和 B.step，检查装配干涉，给我一份可以转发的 HTML 报告并说明能否接收新版。

你会拿到一份可以转发的 HTML 报告。用浏览器打开，就能看到哪些零件移动了、哪里可能装不进去。

第一次比较会下载依赖，无需注册服务或重启助手。处理保密文件前，请确认云端助手会把哪些数据发给服务商。

<details><summary>用示例 STEP 文件试改孔径</summary>

**试改示例滑板。** 按 [First STEP job](INSTALL.md#first-step-job) 设置后，在空文件夹里把下面的指令发给助手。若要离线使用，先在[示例滑板](https://github.com/armpro24-blip/cad-cae-copilot/blob/3f3007b6537a99b24d40bc0d090818fb254d8855/scripts/bench/agent_ab/everyday_commands/slots/slide.step)页面点击 **Download raw file**，把文件放入该文件夹。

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
<details><summary>连接 AI 助手与安装仿真工具</summary>

Claude Code、Codex、Cursor 和 Copilot 等助手通过 MCP 调用本机工具：[build123d](https://github.com/gumyr/build123d) 建模，[CalculiX](http://www.calculix.de/) 仿真。仿真和格式转换请按[完整安装指南](INSTALL.md)配置。

语言模型由你的 AI 助手提供，服务器不需要 API 密钥。各客户端的设置、审批方式，以及[一次批准多次分析](aieng-ui/backend/MCP_SETUP.md#approve-a-bounded-analysis-task)，见[连接 AI 助手](aieng-ui/backend/MCP_SETUP.md)。
</details>

## 工程案例

### 从三视图重建三维安装板，改完孔距再出图

<img src="docs/assets/images/drawing-demo.zh.webp" width="100%" alt="从 DXF 三视图重建安装板，把两个孔各向外移 5 毫米，再生成新图纸。"/>

从标注完整的 DXF 重建安装板，把孔距从 40 改到 50 毫米，再按新图重建一次，核对两个孔的位置。[支持的图纸类型](docs/three-view.md)

### 电机改版后，轴还能穿过外壳吗？

<img src="docs/assets/images/motor.zh.webp" width="100%" alt="两版电机外形尺寸相同。新版的轴向右偏了 1 毫米，碰到两侧外壳。助手在报告里标出了两处干涉。"/>

外形尺寸没变，但轴向右偏了 1 毫米。红色标出轴与两半外壳重叠的位置，这就是装配干涉。我们为演示修改了[Adafruit 3777 电机](https://github.com/adafruit/Adafruit_CAD_Parts/tree/0be074c1c4855bdb660f1d18809d5897756d6f3c/3777%20TT%20Motor)的副本。[模型许可](docs/assets/images/motor-LICENSE.txt)

### 10 个零件，为什么只需要发 4 份模型？

<img src="docs/assets/images/parts-demo.zh.webp" width="100%" alt="夹具拆成底板、盖板、套筒和销。10 件只需 4 份 STEP，另附数量和装配位置。"/>

这套[夹具](docs/software_handoff_research.md)有 1 块底板、1 块盖板、4 个相同的套筒和 4 根相同的销。每种零件只发一份 STEP 模型，另附数量清单和全部 10 个装配位置。[试试拆件指令](docs/prompt-guide.md#work-with-supplier-files)

### 换个仿真软件，算出的钢杆伸长量差多少？

<img src="docs/assets/images/transfer-demo.zh.webp" width="100%" alt="将 CalculiX 算例转成 Nastran 文件，用 MYSTRAN 复算。右端同一点的位移相差 0.52%。"/>

固定钢杆左端，在右端施加 1,000 N 拉力。先用 CalculiX 计算，再转成 Nastran 文件交给 MYSTRAN 复算。右端同一点的伸长量相差 **0.52%**。

<details><summary>钢杆的网格与位移数据</summary>

钢杆尺寸为 40 × 10 × 10 mm，网格含 4 个六面体单元。右端 4 个节点各受 250 N。节点 17 的轴向位移分别为 1.952827 和 1.962887 微米。这个差值只适用于本算例。
</details>

## 不是只看截图

[跨软件转换与核对清单](docs/software_handoff_research.md#convert-a-file) · [三视图重建：可编辑参数与 STEP](docs/three-view.md)

根据工作流的不同，工程里可以包含：

- 生成的 build123d 源码，可按名称修改尺寸。
- STEP/STL/GLB 导出，以及 PDF 和 DXF 工程图。
- 网格、求解输入、原始结果和[工程报告（英文）](https://armpro24-blip.github.io/cad-cae-copilot/report.html)。
- 受力面和固定面的记录（拓扑映射和稳定的 `@face:*` 指针），帮助助手在改型后找回这些面。重新计算前，请核对这些面的位置。

打开[搬运叉案例（英文）](scripts/bench/agent_ab/transfer_fork/DECISION.md)，可以对照可编辑模型复核三次求解记录，不必只看静态渲染图。

把多种载荷下的分析交给同事时，默认导出包只含模型和分析条件。如果对方要直接查看云图，请一并导出一次已保存的求解结果。详见[交接指南](docs/aieng-package-handoff.md)。

<details><summary>接入 text-to-cad 的仿真结果</summary>

使用装有 CAD 依赖的工作台 Python 环境，与工作台共用工程目录。把可信的 text-to-cad 命令 `cad` 加入 PATH。在 `bracket.step` 和 `bracket.json` 所在目录运行 `python -m app.text_to_cad_import bracket --solve`，输出目录 `bracket` 必须尚未创建。已有 `bracket/ccx.inp` 和 `bracket/result.vtu` 时，去掉 `--solve` 即可导入。

打开返回的工程，点选一个面，告诉本地 Agent 想怎么改。让它读取 `aieng.agent_context`，另存模型和工况，重新识别受力面与固定面。用原工程 ID 运行 `python -m app.text_to_cad_import revised --solve --previous PROJECT_ID`，在新工程的 **Compare** 查看差异。

已测 text-to-cad 0.11.31 的单实体线静力工况：一个固定平面、一个受力平面，显式指定弹性参数、屈服强度和网格尺寸。峰值取自 VTU 角节点。比较前请核对载荷、约束、材料和网格是否可比。
</details>

## 结果能信到什么程度

结果供工程评审使用，未经生产认证。

[结果如何分级](docs/cae-credibility-ladder.md) · [修改如何受控](docs/parametric-edit-governance.md) · [哪些在你的电脑上运行](docs/cad_execution_boundary.md)

## 从源码开发

<details><summary>开发环境</summary>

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

## 文档与反馈

[工作台练习](docs/exercises.md#中文) · [仿真安装](INSTALL.md) · [完整文档](docs/README.md) · [参与贡献](CONTRIBUTING.md) · [指令示例](docs/prompt-guide.md)

试过了吗？[告诉我们完成了什么，或卡在哪一步](https://github.com/armpro24-blip/cad-cae-copilot/issues/new?template=try-on-your-part.yml)。反馈会公开，请勿附上文件或保密信息。
