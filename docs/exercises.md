# Workbench exercises · 工作台练习

[English](#english) · [中文](#中文)

## English

The simulation exercises require [installation with CalculiX](../INSTALL.md).

**Try your own STEP.** CAD runs locally, but your agent's provider may receive dimensions. If sharing is unclear, use the sample. Otherwise restart your agent in a new folder containing one STEP copy and send:

```text
Import the only STEP file in this folder into a new project and open the workbench.
Report the solid count and overall X, Y and Z dimensions in mm.
Leave the geometry and source file unchanged.
```

Tabs share the selection for a project. Check the highlighted location before acting.

Zoom in, click the inner wall and wait for **Selection shared for this project**. Keep the hole selected. In the **chat that opened the project**, describe its location and replace **4.4 mm** with your target diameter:

```text
Preview widening this through hole to 4.4 mm. Keep any counterbore and everything else unchanged.
Report the old and new diameters. Check that a pin of the new diameter passes all the way through, allowing contact.
If the selection is unclear, ask me to point again. Do not save.
```

**New chat?** Enter the request in **Goal**, click **Copy task for agent** and paste the full task into the chat. It includes the project ID and selected face.

Before saving, check that **Unsaved proposal** marks the intended hole.

To keep the change, tell your agent: "Validate the exact edit on its own, without comparison code. Stop if it fails or differs from the preview. Otherwise apply it to the project and keep the original STEP file intact."

**Hand off the saved part.** When the project contains both the original and edited STEP, choose **Export → STEP + change list (ZIP)**. Send the ZIP to your colleague. It contains the saved `model.step` and a partial comparison in `model.changes.md`. Loads and simulation results stay in the project. Check fit on the model: a wider hole can still have a narrow ledge inside.

<details>
<summary>Which simulation matches the STEP I received?</summary>

Ask for the `.aieng` project with the saved runs. Give your agent copies of the project and the separate STEP file:

> Which run matches the STEP I received? Skip solving. Compare the STEP file's SHA-256 with the record for each saved run. List the loads and restraints. If the hashes differ, remeasure key dimensions and separate confirmed differences from unresolved ones. What evidence is still missing for sign-off?

A re-export can change the hash. An exact match identifies the file used for the run, but you still need to check the load case and convergence.

</details>

<details>
<summary>Received an .aieng project and need the previous geometry?</summary>

Undo history stays in the sender's workspace. Ask your agent:

> Keep the received project intact. Show which STEP matches the revision immediately before the last edit and how you know. Check the last edit and match STEP hashes against the geometry revisions in saved solver inputs, if available. If unsure, stop and tell me what to request from the sender. Otherwise export that STEP using a new filename without a folder prefix. Verify its hash, open it in a new project and remeasure the changed dimension.

The original STEP can be several edits behind. A new STEP import recovers geometry only. Ask the sender for a saved copy of the earlier project if you also need its loads or results.

</details>

<details>
<summary>Next challenge: extend both slots on the plate</summary>

**Sample edit:** Start in an empty folder and paste the prompt below. If your agent is offline, [download slide.step](../scripts/bench/agent_ab/everyday_commands/slots/slide.step) into the folder first.

```text
If slide.step is missing, download it from
https://raw.githubusercontent.com/armpro24-blip/cad-cae-copilot/3f3007b6537a99b24d40bc0d090818fb254d8855/scripts/bench/agent_ab/everyday_commands/slots/slide.step
Import it into a new project. Preview extending both slots 14 mm toward +X.
Keep the left ends, widths, rounded ends and mounting holes unchanged.
Including counterbores, where is the thinnest wall between slots and holes
before and after? Give both thicknesses. Don't save the edit.
```

The minimum thickness drops from **6.97 mm** at the left ends to **4.76 mm** between the upper slot and the upper-right counterbore. [Try the same plate with manufacturing tolerances](../scripts/bench/agent_ab/everyday_commands/slots/README.md).

</details>

<details>
<summary>Prefer a simulation? Try a beam under two loads</summary>

```text
Model a solid 6061-T6 aluminium beam, 200 mm long, 20 mm wide and 10 mm tall.
Clamp one end. Apply a total of 100 N uniformly downward across the opposite end face.
Ignore gravity. Solve and report the vertical deflection at the free end.
```

Review the modeling plan and solver permissions. Expect about **2.3 mm downward** at the free end. If you get about 0.58 mm, check whether the 20 mm side is vertical.

Then ask:

```text
Change only the total load to 80 N. Compare both runs against a 2.0 mm deflection limit and tell me which passes. Keep both results for review.
```

Check the largest downward deflection at the free end. Expect about 2.30 mm at 100 N (fails) and 1.84 mm at 80 N (passes).

</details>

### Point at what you mean

The workbench shows the model, loads and results in your browser. Three questions stay in view: did it solve, can the result be trusted, and does the design pass?

<img src="../docs/assets/images/workbench.webp" width="100%" alt="The workbench with a solved bracket. Loads and supports are listed on the left, coloured movement fills the middle, the task for the agent is on the right. The bottom bar reads: solved, trusted with reservations, 1 of 1 pass."/>

Click a hole and tell your agent "make this 13 mm". The workbench marks the faces that changed and states the old and new size. You can undo the edit in the same workspace while its snapshot is available.

<table>
  <tr>
    <td width="50%"><img src="../docs/assets/images/point.webp" width="100%" alt="One bolt hole of the bracket is selected and outlined in blue."/></td>
    <td width="50%"><img src="../docs/assets/images/changed.webp" width="100%" alt="The hole is larger. Changed faces are tinted, and a note reads: bracket, diameter 11 to 13 mm."/></td>
  </tr>
  <tr>
    <td align="center">Select a hole</td>
    <td align="center">See what the edit changed</td>
  </tr>
</table>

### Give it a goal

> Remove 40% of the mass from this gripper plate. Under 600 N it may move 0.10 mm at most.

<table>
  <tr>
    <td width="33%"><img src="../demo/before.webp" width="100%" alt="A rectangular aluminium plate drilled for four cups and a central hub."/></td>
    <td width="33%"><img src="../demo/after.webp" width="100%" alt="Two diagonal arms connect opposite cup holes through the hub."/></td>
    <td width="33%"><img src="../demo/field.webp" width="100%" alt="Movement rises from zero at the fixed hub to its peak at the outer edge of the more heavily loaded arms."/></td>
  </tr>
  <tr>
    <td align="center"><strong>698 g</strong><br>The drilled plate</td>
    <td align="center"><strong>399 g</strong><br>Mounting rings keep their full thickness</td>
    <td align="center"><strong>0.0841 / 0.0843 mm</strong><br>Peak displacement (coarse / fine)</td>
  </tr>
</table>

The calculation assumes a rigid hub. Strength, fatigue and mount flexibility still need review. [Check the results](../scripts/bench/agent_ab/step_handover/robot_plate/README.md) or [download the solved project](https://github.com/armpro24-blip/cad-cae-copilot/raw/refs/heads/main/docs/assets/gripper/carrier.aieng).

<details>
<summary>Would it pass a tighter limit? Check without solving again</summary>

Give your connected agent access to the downloaded file and ask:

```text
Open carrier.aieng in a new project. Without solving again, check the 600 N load and the peak displacement on each saved mesh. Do both meet 0.10 mm? What if the limit were 0.0842 mm?
```

**Expected result:** Both meshes pass at 0.10 mm. At 0.0842 mm the coarse mesh passes (0.084089 mm) and the finer mesh fails (0.084302 mm). Check convergence before accepting the tighter limit.

</details>

<details>
<summary>More worked examples</summary>

- [How far can you extend two slots while keeping 4 mm of material?](../scripts/bench/agent_ab/everyday_commands/slots/README.md) Try the STEP task in English or Chinese.
- [Cut 12.5% of the mass from a real STEP part](../scripts/bench/agent_ab/step_handover/README.md) and check the answer with one solve.
- [Three blind design trials](../scripts/bench/agent_ab/step_handover/blind_suite/README.md), including a lighter part that missed the convergence check.
- [Which load governs each side of a post?](../scripts/bench/agent_ab/step_handover/case_trial/README.md)
- [Why a lighter pull fixture was rejected](../scripts/bench/agent_ab/step_handover/pull_fixture/README.md), beside [a lighter tie that passed](../scripts/bench/agent_ab/step_handover/edit_control/README.md).
- [Can the old bushes fit the revised plate?](../scripts/bench/agent_ab/everyday_commands/bushes/README.md)
- [Why keep the original plate when a wider opening saves 10.7 g?](../scripts/bench/agent_ab/step_handover/window_plate/README.md)
- [Can another engineer audit a design from its package alone?](../scripts/bench/agent_ab/step_handover/package_audit/README.md)
- [A solved cantilever from start to report](../docs/cad-cae-value-demo.md)

</details>

## 中文

仿真练习需按[完整安装指南](../INSTALL.md)配置 CalculiX。

**换成自己的 STEP。** 建模在本机运行，但助手的服务商可能收到零件尺寸。不确定能否共享时，请继续用示例。确认后把一份 STEP 副本单独放进新文件夹，在那里重启助手，发给它：

```text
将这个文件夹里唯一的 STEP 文件导入新工程，打开工作台。
告诉我有几个实体，以及 X、Y、Z 三个方向的外形尺寸（毫米）。
不要修改几何或原文件。
```

同一工程的标签页共享选区。确认高亮位置后再操作。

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

**用示例试改：** 在空文件夹中启动助手，粘贴下面的指令。如果助手无法联网，先把 [slide.step](../scripts/bench/agent_ab/everyday_commands/slots/slide.step) 下载到这个文件夹。

```text
如果没有 slide.step，请先从这里下载：
https://raw.githubusercontent.com/armpro24-blip/cad-cae-copilot/3f3007b6537a99b24d40bc0d090818fb254d8855/scripts/bench/agent_ab/everyday_commands/slots/slide.step
用它新建工程。预览把两条长圆槽向 +X 方向各加长 14 mm，
保持左端位置、槽宽、圆头和安装孔不变。算上沉孔，改动前后
槽与安装孔之间最薄处分别在哪里、还剩多厚？不要保存改动。
```

最薄处从两条槽的左端移到上方槽的右端与右上沉孔之间，厚度从 **6.97 mm** 降至 **4.76 mm**。[再试试考虑制造公差的情况](../scripts/bench/agent_ab/everyday_commands/slots/README.md)。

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

### 指着模型说

工作台在浏览器里显示模型、载荷和结果。底栏一直回答三个问题：算完了吗，结果可信吗，设计合格吗。

<img src="../docs/assets/images/workbench.webp" width="100%" alt="工作台里已求解的支架。左侧列出载荷和约束，中间是位移云图，右侧填写交给助手的任务。底栏显示：已求解，结果有保留，1 项要求中 1 项合格。"/>

点一个孔，对助手说“这个改成 13 mm”。工作台会标出变化的面，写明改前和改后的尺寸。只要快照还在，就能在原工作区撤销这次修改。

<table>
  <tr>
    <td width="50%"><img src="../docs/assets/images/point.webp" width="100%" alt="支架上的一个螺栓孔被选中，用蓝线标出。"/></td>
    <td width="50%"><img src="../docs/assets/images/changed.webp" width="100%" alt="孔变大了。变化的面已着色，提示写着直径从 11 改为 13 mm。"/></td>
  </tr>
  <tr>
    <td align="center">选中一个孔</td>
    <td align="center">看清改了什么</td>
  </tr>
</table>

界面默认英文，可在设置里切换为中文。

### 给它一个目标

> 这块抓手板减重 40%。在 600 N 载荷下，最多移动 0.10 mm。

<table>
  <tr>
    <td width="33%"><img src="../demo/before.webp" width="100%" alt="钻有四个吸盘孔和一个中心孔的矩形铝板。"/></td>
    <td width="33%"><img src="../demo/after.webp" width="100%" alt="两条斜臂穿过中心，连接对角的吸盘孔。"/></td>
    <td width="33%"><img src="../demo/field.webp" width="100%" alt="位移从固定的中心处的零开始增大，在受力较大的臂外缘达到峰值。"/></td>
  </tr>
  <tr>
    <td align="center"><strong>698 g</strong><br>钻孔板</td>
    <td align="center"><strong>399 g</strong><br>安装环保持原厚度</td>
    <td align="center"><strong>0.0841 / 0.0843 mm</strong><br>峰值位移（粗网格 / 细网格）</td>
  </tr>
</table>

计算假设中心安装处为刚性。强度、疲劳和安装处的柔性仍需复核。[查看结果](../scripts/bench/agent_ab/step_handover/robot_plate/README.md)，或[下载已求解的工程](https://github.com/armpro24-blip/cad-cae-copilot/raw/refs/heads/main/docs/assets/gripper/carrier.aieng)。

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

- [给一个真实 STEP 零件减重 12.5%](../scripts/bench/agent_ab/step_handover/README.md)，用一次求解检查答案。
- [三次盲测设计](../scripts/bench/agent_ab/step_handover/blind_suite/README.md)，其中一个更轻的零件没有通过收敛检查。
- [立柱的每一侧由哪个载荷决定？](../scripts/bench/agent_ab/step_handover/case_trial/README.md)
- [为什么否决更轻的拉伸夹具](../scripts/bench/agent_ab/step_handover/pull_fixture/README.md)，以及[一个通过审查的更轻拉杆](../scripts/bench/agent_ab/step_handover/edit_control/README.md)。
- [底板改版后，旧衬套还能用吗？](../scripts/bench/agent_ab/everyday_commands/bushes/README.md)
- [开口加宽后减轻了 10.7 g，为什么还要保留原方案？](../scripts/bench/agent_ab/step_handover/window_plate/README.md)
- [另一位工程师能否只凭工程文件完成复核？](../scripts/bench/agent_ab/step_handover/package_audit/README.md)
- [一根悬臂梁，从建模到报告](../docs/cad-cae-value-demo.md)

</details>
