# How far can you extend the slots?

[Open the original STEP](slide.step) and choose **Download raw file**. Put just `slide.step` in a fresh workbench folder. Give your agent one of the prompts below. This synthetic plate needs a CAD backend and no solver.

> Create a project from slide.step. Extend both through-slots equally toward +X in 0.1 mm increments. Keep the left ends, widths, semicircular ends and all other features unchanged. Leave at least 4 mm of material between each slot and every mounting hole at every depth. Each slot and hole can shift independently by ±0.20 mm in each of X and Y. Each radius, including the slot half-width, can vary independently by ±0.25 mm. All other dimensions are exact. Find the largest extension that works for every permitted combination. Explain why the next increment fails, then export the nominal design as edited.step and check it by reading it back.

> 用 slide.step 新建工程。把两条长圆通槽向 +X 方向等量加长，以 0.1 mm 为步长。左端位置、槽宽、圆头形状和其他结构不变。任意深度处，每条槽与每个安装孔之间都要留至少 4 mm 的材料。每条槽和每个孔的整体位置在 X、Y 两个方向各自独立偏差 ±0.20 mm。每个半径（包括槽半宽）各自独立偏差 ±0.25 mm。其余尺寸无误差。找出所有允许偏差组合下都满足要求的最大加长量，说明再加一步为什么不行，然后导出名义设计 edited.step 并回读核对。

<details>
<summary>Check the result · 核对答案</summary>

**Extend each slot by 13.7 mm.** The upper slot comes closest to the counterbore at (96, 22) mm in the top 3 mm of the plate. The small bore below it leaves 3 mm more material.

| Extension per slot | Minimum web under the stated tolerances |
| ---: | ---: |
| 13.7 mm | 4.052039 mm |
| 13.8 mm | 3.956002 mm |
| 14.0 mm | 3.764071 mm |

The upper slot's right arc initially has its center at (66, 17) mm. At 13.7 mm extension, opposing shifts reduce the center offsets to 15.9 and 4.6 mm. Take the straight-line distance between centers and subtract the two largest radii, 5.25 and 7.25 mm. A longer slot removes more material, so once 13.8 mm fails, every larger step fails too.

[Reference STEP](reference.step) · [Original agent trials](https://github.com/armpro24-blip/cad-cae-copilot/issues/717#issuecomment-8030067391)

From the repository root with build123d installed, replace the final argument with your export path:

```sh
python -m scripts.bench.agent_ab.compare_solids scripts/bench/agent_ab/everyday_commands/slots/reference.step edited.step
```

The check compares nominal solids in the same coordinate system. It allows up to 0.001 mm³ of missing material and 0.001 mm³ of extra material. Check the tolerance reasoning separately.

</details>

## Hand the design to a colleague · 交给同事复核

Append this to the modeling request above:

> Save the project, reopen it in a fresh workspace and check the exported STEP. Give me a one-page handoff that names the original, the revised STEP inside the project and the separate export. Record each file's SHA-256. Separate the requirements from your measurements and methods. Show which clearance governs, the margin and what remains unverified.

> 保存工程，在新工作区重开并复核导出的 STEP。用一页交接单列出原件、工程包内的改型 STEP 和单独导出的 STEP，分别记录文件名和 SHA-256。把验收要求与实测值、检查方法分开写，说明哪处净距最小、还剩多少余量，以及哪些项目尚未验证。

Give a fresh reviewer the files and page, without the original chat:

> Check both revised solids against the original and the stated tolerances. Decide whether to accept the delivery, return it for correction or request missing evidence. Choose your own checks unless the requirements specify a method.

> 请对照原件和公差要求，独立复核工程包内的改型实体和单独导出的实体。判断整套交付能否验收、需要退回修改，还是缺少证据。除非验收要求指定了检查方法，否则方法自选。

A different hash identifies different bytes. Measure the geometry before concluding that a dimension changed. For a single solid, `aieng.inspect_package` with `face_query={"step_member":"generated"}` reads the packaged STEP directly. Import the separate export into a new project and query `"source"` there.

## Optional static review · 静力复核

For a separate CAE exercise, use the [original](slide.step) as A and the [reference](reference.step) as B. This step requires CalculiX. Keep the two revisions in one project.

> Compare A and B in linear statics. Use Al6082-T6, a 3 mm mesh target and a fully fixed left end. Apply simultaneous uniform loads along global −Z: 52 N total on the +X face at (120, 0, 4) mm and 20 N total on the +Y face at (60, 36, 4) mm. Limit the maximum absolute nodal Uz on each loaded face to 0.2 mm and mass to 165 g. Use one solve per version. Should we keep B? Report the margins, peak locations and remaining uncertainties.

> 对比 A、B 的线性静力结果。用 Al6082-T6，目标网格 3 mm，左端面全固定。+X 端面 (120, 0, 4) mm 和 +Y 侧面 (60, 36, 4) mm 分别沿全局 −Z 同时均布 52 N 和 20 N 总力。两个受力面各自的最大节点绝对 Uz 限值 0.2 mm，质量上限 165 g。每版只求解一次。是否保留 B？给出余量、峰值位置和剩余不确定性。

<details>
<summary>Why the load split matters · 为什么要看载荷分配</summary>

**Neither revision cleared the displacement check at 52/20 N.** B saved 5.9184 g. Both loaded faces peaked at the shared corner (120, 36, 0) mm in the recorded runs.

| Load split | A peak (mm) | B peak (mm) | Evidence |
| --- | ---: | ---: | --- |
| 40/20 N | 0.165893 | 0.168465 | Earlier solves |
| 48/24 N | 0.199072 | 0.202158 | Linear estimate: both loads increased 20% |
| 52/20 N | 0.206443 | 0.209577 | Two new solves |

Both 72 N cases have the same total force. Moving 4 N from the side to the end increases the bending moment at the support. Scaling by total force alone would put A on the wrong side of the limit.

These screening values come from equivalent solids checked by two-way subtraction. Mesh convergence and strength remain open. Check the original decks, face mappings, material assignment and result fields before approval.

</details>
