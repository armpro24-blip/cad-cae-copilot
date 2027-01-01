# What to say — driving the workbench by prompt

You do not learn a tool vocabulary. You describe what you want in a normal
sentence to a connected agent (Claude Code, Codex, Cursor, …) and it picks the
tools. This page lists sentences that work, in the order a real job runs.

Setup is separate: see [`MCP_SETUP.md`](../aieng-ui/backend/MCP_SETUP.md).
Before the first job, ask: “请先确认工作台已连接，并能读到 CAD 和 CAE 使用指南。”
The agent can check this without creating a part. If it sees the tools but cannot
read the guides, fix the installation before using the examples below.

Chinese works as well as English — say it however you normally would.

---

## Work with supplier files

Use the [full MCP setup](../INSTALL.md) for comparison and conversion. Give the agent the file paths.

- **Open a native part:** “Convert bracket.SLDPRT to STEP and flag anything I should check before machining.” `aieng.convert_file` with target `step` needs the optional cadmpeg converter for SOLIDWORKS parts. Check dimensions against the drawing. STEP carries geometry, not the feature history.
- **Review a revision:** “Compare A.step with B.step. List hole changes and shifts in millimetres. Save a PDF for the supplier.” Check the indicated locations against your mating parts before deciding whether the new version fits.
- **Split an assembly:** “Pack one STEP per part definition, quantities and assembly positions into a ZIP.” Keep the manifest with the parts. Repeated instances share a file. [Assembly requirements and limits](software_handoff_research.md#split-a-step-assembly-for-supplier-review).
- **Issue a drawing:** “Make a third-angle PDF and DXF for this bracket, revision B. Flag missing dimensions.” These are [drawing views](three-view.md), not laser cutting paths.
- **Transfer a simulation:** “Convert this input to Nastran. List the loads and supports and stop if anything would be lost.” The reader handles [common linear cases from Abaqus, Nastran and Ansys](software_handoff_research.md#convert-a-file). Check the transfer notes before solving.

## 1. Make something

> 做一个 CNC 铝合金支架，底板 120×80×8 mm，四个 M6 安装孔，加一条加强筋。

> Model a 100×20×10 mm cantilever beam I can run a static analysis on.

The agent shows you a **modeling plan** first — parts, key dimensions,
assumptions — and waits for your approval before touching geometry. Approve,
revise, or cancel. After that it iterates without re-asking for every step.

You get back a 4-view image plus measured numbers (sizes, proportions, whether
any part is floating or asymmetric), so you can judge it without opening a CAD
seat.

**Say this if it looks wrong:** just describe the problem —
*"筋太薄了"*, *"孔离边太近"*, *"the arm should reach the base plate"*.

## 2. Check it before trusting it

> 这个零件能加工吗？按 CNC 铝的规则检查一下。

> Review this design and tell me what you'd fix first.

Returns a deterministic audit — minimum wall thickness, hole sizes and
edge distances, floating parts, missing mounting interfaces — each finding
naming the rule and threshold it used. It is a heuristic DfM check, not a GD&T
solver, and it says so.

### Will the revised flange fit?

Save [D.step](https://github.com/armpro24-blip/cad-cae-copilot/blob/358151f8182eec6c25a4c68fb04e9e084f67122a/scripts/bench/agent_ab/plate_revision/D.step) and [E.step](https://github.com/armpro24-blip/cad-cae-copilot/blob/358151f8182eec6c25a4c68fb04e9e084f67122a/scripts/bench/agent_ab/plate_revision/E.step) together using **Download raw file**. Open that folder with your CAD agent and ask:

```text
D.step is the original flange. The supplier says E.step fits the same fixture.
Compare the two files. Can all six 5 mm pins at the original hole centers
enter E together? Keep the flange center and orientation fixed.
Use nominal dimensions. Explain your decision and leave both files unchanged.
```

**改版法兰还能装上吗？** 用 **Download raw file** 下载上面两个文件，放在同一文件夹。用已连接工作台的助手打开该文件夹，问：

```text
D.step 是原法兰。供应商说 E.step 还能装在原夹具上。
比较两份文件。原来六个孔中心各有一根直径 5 mm 的定位销，
法兰中心和朝向不变，六根销能同时插进 E 吗？
按名义尺寸说明判断依据，不修改文件。
```

<details>
<summary>Check your answer · 核对答案</summary>

**No.** Both flanges have six 6 mm holes and the same volume. The bolt circle grew from 54 to 58 mm in diameter, moving each hole 2 mm outward. Each 5 mm pin has just 0.5 mm of radial clearance. All six interfere by 1.5 mm.

**装不上。** 两版体积相同，六个孔的直径也都是 6 mm。分度圆直径从 54 mm 增至 58 mm，每个孔心向外移了 2 mm。直径 5 mm 的销只有 0.5 mm 径向间隙，六处都干涉 1.5 mm。

</details>

## 3. Change a dimension

> 把壁厚改成 5mm。

> Make the beam 8 mm thick instead of 10.

Fast path: no regeneration, no LLM guessing. You also get a **regression diff**
that says whether only the part you targeted changed — if a shared constant
moved other parts too, it tells you.

**Requires the model's dimensions to be named constants.** Agent-built models
normally are; if the response says there are no editable parameters, ask:

> 把这些尺寸改成可编辑的具名常量，几何不要变。

**Want to see the options first?**

> 这个模型有哪些尺寸是可以直接改的？

### Move two holes on an imported STEP

Save ByteChild's [ESP32_bracket.step](https://raw.githubusercontent.com/VORONDesign/VoronUsers/8e5067f4f6457da8a552983dd210ec48c40be2ca/printer_mods/ByteChild/ESP32_DIN_Rail_Bracket/ESP32_bracket.step) in an empty folder ([VORONDesign/VoronUsers, GPL-3.0](https://github.com/VORONDesign/VoronUsers/blob/8e5067f4f6457da8a552983dd210ec48c40be2ca/LICENSE.md)). This exercise uses a new board spacing. Pick one prompt.

将上面的支架文件放进空文件夹。假设要适配一块孔距不同的新板，任选一段发给助手。

```text
Import ESP32_bracket.step into a new project. Preview moving the two
positive-X corner mounting holes to 23.6 mm center spacing. Keep their
midpoint and direction. Move both chamfers with each hole. Leave the
outline and everything else unchanged. Measure the old and new spacing.
Does each top opening leave at least 0.15 mm to the outer edge?
Show how you checked the original holes are gone. Do not save.
```

```text
将 ESP32_bracket.step 导入新工程。只预览把正 X 侧两个角部安装孔的
中心距改为 23.6 mm。保持中点和排列方向，两端倒角随孔移动。
外轮廓和其余结构不动。复测前后孔距和两个上孔口到外边缘的
最小净边距，是否都至少有 0.15 mm？说明如何确认没留下旧孔。不要保存。
```

<details>
<summary>Check your answer · 核对答案</summary>

**0.20 mm at each rim.** Moving each hole 0.30 mm outward along Y increases the spacing from 23.0 to 23.6 mm. Each 3.5 mm top opening keeps 0.05 mm more material than required. Cutting over the old holes would leave slots. Check for round 1.9 mm bores between the chamfers.

**两个上孔口各剩 0.20 mm。** 两孔沿 Y 向两侧各移 0.30 mm，中心距从 23.0 增至 23.6 mm。直径 3.5 mm 的上孔口各有 0.05 mm 余量。直接叠加切孔会留下长槽，应确认两端倒角之间仍是直径 1.9 mm 的圆孔。

</details>

### How far can one pin travel through both slots?

Download the [hanger STEP](https://raw.githubusercontent.com/FreeCAD/FreeCAD-library/398e28462638aa1ce4d234d187b169a271d557bf/Industrial%20Design/Connectors/Ironsmith%20Parts/SAET200_L64_H83.step) by BERSERK from the FreeCAD Parts Library ([CC BY 3.0](https://github.com/FreeCAD/FreeCAD-library/blob/398e28462638aa1ce4d234d187b169a271d557bf/LICENSE-Assets)). Import it into a new project. Choose one prompt below. No solver needed.

下载上面的吊架 STEP，导入新工程。任选下方一条指令，无需仿真。

```text
On each side of the hanger, turn just the middle hole in the row of three
into a symmetric through slot along Z. Keep the original hole diameter as
the slot width. One straight 3.6 mm pin along X passes through both slots.
Can its center travel 4 mm either way from the original nominal center?
Keep at least 0.2 mm radial clearance throughout and 2.5 mm of material
between each slot and its neighboring holes. Each slot and neighboring
hole can shift independently by ±0.2 mm along Z. Everything else is exact.
If necessary, reduce travel in 0.1 mm steps. Preview the shortest slots
for the maximum guaranteed travel. Check that nothing else changes.
Do not save.
```

```text
两侧耳板各有一排三个孔。
请只把各排中间孔改成沿 Z 的对称长圆通槽，宽度等于原孔径，两侧共用一根沿 X 的直径 3.6 mm 销。
希望销心从原名义中点上下各走 4 mm，整个行程中销和槽壁至少留 0.2 mm 径向间隙，槽与上下邻孔之间至少留 2.5 mm 材料。
每条槽和每个邻孔可各自独立沿 Z 平移 ±0.2 mm，其余尺寸准确，销不倾斜。
若做不到，请给出以 0.1 mm 为步长的最大保证单边行程，预览能实现它的最短对称槽，核对其余结构不变。
只看预览，不落盘改型。
```

<details>
<summary>Check your answer · 核对答案</summary>

**2.9 mm each way.** Both slots are 4 mm wide and 10.2 mm long overall. The 3.6 mm pin plus clearance fills the width. The straight section extends 3.1 mm each way from the center. A 0.2 mm shift leaves 2.9 mm of guaranteed travel.

Why stop there? The neighboring holes are 10 mm away. Subtract the two 2 mm radii, 3.1 mm to the slot end center and 0.4 mm for opposing shifts. That leaves exactly 2.5 mm of material. Another 0.1 mm of travel would leave 2.4 mm.

**上下各 2.9 mm。** 两槽均宽 4 mm、总长 10.2 mm。直径 3.6 mm 的销加上两侧间隙正好占满槽宽。槽中心到圆头中心为 3.1 mm，扣除 0.2 mm 的位置偏差，保证行程为单边 2.9 mm。

相邻孔中心距为 10 mm。减去两个 2 mm 的半径、3.1 mm 的延伸量和相向偏移的 0.4 mm，刚好剩 2.5 mm 材料。行程再增加 0.1 mm，最薄处就只剩 2.4 mm。

</details>

### Can you get more travel by cutting alone?

Save wile-e1's [panel clip](https://raw.githubusercontent.com/VORONDesign/VoronUsers/8e5067f4f6457da8a552983dd210ec48c40be2ca/printer_mods/wile-e1/Deck_Panel_Support_Clips/wile.e-deck_panel_support_lower_adjustable%283-6mm%29.stp) as `clip.step` in an empty folder ([VoronUsers, GPL-3.0](https://github.com/VORONDesign/VoronUsers/blob/8e5067f4f6457da8a552983dd210ec48c40be2ca/LICENSE.md)). Pick one prompt.

将上面的面板夹另存为 `clip.step`，放进空文件夹。任选一段发给助手。

```text
Import clip.step. A screw runs along X with a 3.2 mm shank and a
6 mm diameter, 2 mm tall cylindrical head seated in the recess.
Allow 0.1 mm radial clearance for both. How far can it slide along Y?
Preview 4.6 mm total travel. Keep the midpoint, slot widths and seat
depth. Leave at least 1 mm at both ends at the seat. Try cutting only.
If that fails, you may also add material locally around the slot.
Preserve the bounding box and other features. Verify insertion and
the entire travel. Explain any limits. Do not save.
```

```text
导入 clip.step。螺钉轴线沿 X，杆径 3.2 mm，圆柱头直径 6 mm、高 2 mm，
头底贴在槽内台面。杆和头各留 0.1 mm 径向间隙，沿 Y 的总行程是多少？
只预览把总行程增至 4.6 mm。保持中点、两层槽宽和台面深度，
台面处槽两端各留至少 1 mm 边距。先试只切料；做不到时允许在槽边局部补料。
保持外包尺寸和其他结构不变。验证装入路径和全行程，说明限制。不要保存。
```

<details>
<summary>Check your answer · 核对答案</summary>

**The head limits travel to 3.4 mm.** The shank allows 3.6 mm. For 4.6 mm, the head needs 5.4 mm on each side of the midpoint (2.3 travel + 3 radius + 0.1 clearance). At the seat, the sloped edge is only 5.357 mm away. Cutting alone would break through.

[Two verified previews](https://github.com/armpro24-blip/cad-cae-copilot/issues/960#issuecomment-8145416086) add material at the slope. Insert the screw at the midpoint, then slide it. Insertion at the positive Y limit fails. The round pad leaves a minimum end margin of 1 mm and the rectangular pad leaves 1.1 mm. Both checks use nominal dimensions.

**螺钉头把总行程限制在 3.4 mm**，螺杆本可走 3.6 mm。要走 4.6 mm，头部每侧需要 5.4 mm（单边行程 2.3 + 半径 3 + 间隙 0.1）。台面中点到斜边只有 5.357 mm，单靠切料会穿透。

两种方案都在斜边局部补料。先从中点装入，再向两端滑动；在 Y 正向极限位置无法直接装入。圆形补块的最小边距为 1 mm，矩形补块为 1.1 mm。两者均按名义尺寸核验。

</details>

## 4. Run a static analysis

> 左端固定，右端加 50N 向下的力，用 6061 铝，跑一个静力学分析。

The agent picks the faces from the live model, sets up material / support /
load, meshes, and **pauses for your approval before the solver runs**. You get
max displacement, max von Mises stress, and where the peak is.

### Saying where it is held and where the load acts

This is the part engineers say is hard to write down. You do not need face ids
or coordinates — ordinary engineering words work, in Chinese or English:

| You say | It binds |
|---|---|
| 底面固定 / fix the bottom | the downward-facing planar face |
| 螺栓孔固定 / fixed at the bolt holes | the whole hole pattern of one size |
| 轴承孔 / the bore of `bearing_boss` | the wall of that hole, not its floor |
| 轴的外圆 / the outer cylinder of `shaft` | the round outside surface, when there is only one |
| 肋的顶面加载 / load on `rib_main` top | that part's most upward-facing surface |
| 最大平面 / the largest flat face | the biggest planar face |
| 最上的顶面 / the outermost top | the top-facing face furthest up (an open housing's rim, not its inner floor) |
| 右侧 / +X side | the face pointing that way |
| `@face:face_005` | exactly that face, no interpretation |

Not everything is a push on a fixed part. These work the same way:

| You say | What is solved |
|---|---|
| 考虑自重 / include its own weight; 3g sideways | a steady acceleration of the whole part |
| 轴端加 25 N·m 扭矩 / 25 N·m torque on the shaft end | the torque about the axis you name |
| 力作用在法兰外 80 mm 处 / a force 80 mm beyond the flange | a remote force: force plus its moment on the face |
| 孔里的销钉向右压 2 kN / a pin pushes 2 kN to the right in this hole | a bearing load, on the pushed side only |
| 底面可以滑动 / the bottom can slide | held normal to the face, free along it |
| 只算一半，左边是对称面 / half model, symmetric on the left | a symmetry plane; give the load on the modelled half |
| 销孔铰接 / hinged at the pin hole | free to turn about the pin |

Scoping by part name is what resolves the usual ambiguity: `底面` on a whole
assembly may be several faces, `base_plate 底面` is one.

**It answers back in the same language**, so you can check it before any solving
happens:

```
fixed (all DOF 1-3): @face:face_005  plane  9521.5 mm²  normal=[0,0,-1]  on base_plate
load: 500 N along [0.00, 0.00, -1.00] on @face:face_012  plane  235.8 mm²  on rib_main
material: Al6061-T6 (E=69 GPa, ν=0.33)
```

If your wording could mean two different faces, it **stops and lists them**
rather than picking one — you will see `needs_user_input` with the candidate
faces, their sizes and directions. A sloped face (the top of a triangular
gusset) is accepted but labelled `inclined 32° from top`, so you know it is not
flat-on. A load of 0 N is refused outright: it would solve happily and report
zero stress.

Scope today is **linear static only**. Results are mesh-dependent until you ask
for a convergence study, and a solver run is evidence — not certification. The
workbench states that in its own output; it will not report a solve it did not
actually run.

### Writing it down as a requirement

If the load case is part of the spec — not a one-off question — record it, and
say what the part must survive:

> 记一个工况叫 motor_thrust：底面固定，肋顶面 500N 向下，安全系数不低于 2，
> 位移不超过 0.5mm。

It is checked as you write it: if "底面" could mean two faces, it stores nothing
and shows you the candidates. Later, `跑 motor_thrust 这个工况` applies exactly
what was recorded, and after solving you get each criterion back as
**pass / fail / unknown** — a criterion the run could not measure stays
`unknown` with the reason, never a quiet pass.

The requirement survives rebuilds and geometry changes, so "did this design
still meet the spec?" stays answerable.

**Then:**

> 结果怎么样？哪里最危险？

> Generate an engineering report for this.

Say "as PDF" to get a PDF beside the HTML.

> 给这个零件出一张工程图，图号 B-001，未注公差 ISO 2768-mK。

You get a PDF and a DXF with three views, dimensions, hole callouts and a title
block. Change the model afterwards and the drawing is redrawn. Anything it could
not dimension is listed on the sheet; have someone check it before it goes to a
workshop.

### How far does the flange move during heating and cooling?

> Start at 20 °C. Heat the inlet face to 80 °C over 60 seconds, then cool it
> back to 20 °C over 120 seconds. Use 2-second steps. Show the largest
> sampled axial movement relative to the mount and when it occurs.

Confirm the axis, supports, temperature sets and material properties first.
Use `cae.apply_setup_patch` to set `thermal_structural` with `thermal_cycle`,
then `cae.run_simulation_pipeline` after approval. Use linear ramps with
breakpoints on the time grid and at most 100 increments. Compare signed
displacements at matching times. Samples cannot rule out a peak between steps.

## 5. Optimize the size

The optimizer runs the real solver on eligible candidates:

> 在满足强度的前提下，把这个梁做得更轻一点。

> Sweep the thickness from 6 to 10 mm and find the lightest one that stays
> under half of yield.

The ranked table shows solver results for solved variants and reasons for skipped ones. **The baseline is not modified** unless you say
so:

> 把最优的那个应用上去。

Measured on the reference cantilever (real Gmsh + CalculiX): 6 mm → 40.4 MPa /
mass 12000, 10 mm → 14.5 MPa / mass 20000, winner 6 mm under a 138 MPa
allowable. Both agree with hand calculation to ~3%. A variant that fails to
build or solve is reported honestly and never recommended.

**Two or more dimensions at once:**

> 同时调壁厚和筋高，找最轻的组合。

**Screen for three-axis access before solving.** Give the agent the cutter diameter and every permitted setup direction. For example:

> 用直径 6 mm 的平底立铣刀，只允许从上面和下面进刀。优化孔径，跳过刀具受阻或无法判定的方案，并告诉我原因。

Both `opt.sizing_sweep` and `opt.doe_sizing_study` accept this optional input:

```json
{"cnc_access": {"tool_diameter_mm": 6, "directions": [[0, 0, 1], [0, 0, -1]]}}
```

Vectors point from the surface toward the spindle in model coordinates. Each rebuilt candidate gets a sampled check on its entire STL surface. Only `clear` candidates proceed to simulation. Inspect `cnc_access` on each ranked row for a `blocked` witness or an `unknown` reason. Without this option the optimizer skips the access check.

A clear result means the sampled surfaces admit the modeled cutter. Finite sampling can miss obstacles or reject feasible cuts. The screen assumes unlimited reach and omits the holder, fixtures, raw stock and toolpaths. It does not certify machining feasibility.

**[Let the agent choose the shape](../scripts/bench/agent_ab/step_handover/redesign/README.md)**: protect mounting surfaces, screen edits before meshing and check a 48% lighter candidate.

## 6. Ask whether the number is actually converged

Any single solve is mesh-dependent. Ask for the check in a sentence:

> 这个结果收敛了吗？换几个网格密度验证一下。

> Is this mesh-converged? Run a convergence study.

Solves the same part at several mesh densities and reports a Grid Convergence
Index per metric, plus a Richardson-extrapolated value. On the reference
cantilever: extrapolated **14.875 MPa** against a closed-form **15.00 MPa**, with
a **1.31%** numerical uncertainty band — i.e. converged.

A GCI bounds *discretization* uncertainty only. It does not say the model is
right — wrong loads, wrong supports, or the wrong physics stay wrong at any mesh
density.

## 7. Topology optimization

> 帮我做一个拓扑优化，看看材料该怎么分布。

Derives the design space, supports, and loads from the CAE setup you already
have — no need to restate the physics.

**It will tell you when your part is the wrong shape for the 2D idealization.**
The 2D plane is spanned by the part's two largest dimensions, so a plate or
bracket loaded in *bending* (the load pressing on its face) has no in-plane
force at all — plane-stress cannot represent that, in any plane. You get a
refusal saying exactly that, pointing at 3D, instead of a plausible-looking
result computed for someone else's load case. In-plane loading (a shear web, a
frame pulled in its own plane) is the 2D path's home ground.

**3D is experimental** and the output is a mesh proxy — usable for shape
insight, not production CAD. The tool labels it that way rather than pretending
otherwise.

The design space defaults to the **largest single solid**. If your load lands on
a different body — a rib on a base plate — the tool says so by name and asks
which design space you meant, rather than optimizing the plate as if the rib
were not there.

## 8. Say how the parts go together

> 这是三个零件：机壳、端盖、轴。端盖用螺栓压在机壳顶缘上，轴装在机壳的轴承孔里。

You describe the joints the way you would to a colleague — which parts, which
faces, and what kind of joint. The workbench binds each interface to real B-Rep
faces and then **checks the joint against the geometry**, so a mistake surfaces
while it is still cheap:

- A tie / weld / bolt whose two faces **do not touch** is refused outright — you
  cannot join across a gap at any scale — and it is left out of the analysis
  model rather than silently transferring load across empty space.
- A shaft-in-bore or gear mesh can be stated as such (`concentric`, `tangent`),
  and a pair whose axes do not actually line up is marked invalid.
- An interface that resolves to **no faces** blocks the assembly as unsafe to
  solve, and one that covers essentially the whole part is flagged as
  over-broad — tying down more of the part than really mates over-constrains it.

Ask *"这个装配现在有什么问题?"* at any point and you get the refused joints and
blocking interfaces by name.

Assembly connections defined this way are
**simplified proxies**: no nonlinear contact, no bolt preload, no friction. What
the workbench verifies is that the joints are geometrically possible and
correctly bound — not that the assembly's stresses are right. Treat an assembly
result as a layout and load-path check, not as a qualified analysis.

### Does the gap close under a prescribed movement?

> In this millimetre STEP assembly, hold the lower block fixed and move the
> upper block down 0.1 mm. Show where the faces engage, the gaps and reactions.

For this separate solve, use `cae.analyze_step` with `contact` and
`mesh_size_mm`. Confirm each solid's material and restraints, the search gap
and penalty stiffness before approval. Only planar, frictionless contact is
supported. Prescribe displacements, not forces. Optional bolt preload models
locked contraction of one Z-axis through-bolt with integral head and nut.

### Can the ring reach the groove?

Save [schlank's 100 mm adapter](https://raw.githubusercontent.com/VORONDesign/VoronUsers/8e5067f4f6457da8a552983dd210ec48c40be2ca/legacy_printers/printer_mods/schlank/turbocharger/step/hose_adapter_100mm.stp) in an empty folder ([VORONDesign/VoronUsers](https://github.com/VORONDesign/VoronUsers/tree/8e5067f4f6457da8a552983dd210ec48c40be2ca/legacy_printers/printer_mods/schlank/turbocharger), [GPL-3.0](https://github.com/VORONDesign/VoronUsers/blob/8e5067f4f6457da8a552983dd210ec48c40be2ca/LICENSE.md)). This exercise adds a rigid ring to a flexible hose design.

将上面的转接头保存到空文件夹，任选一段发给已连接工作台的助手。

```text
Can a rigid ring slide straight over the round end of hose_adapter_100mm.stp
and sit centered in the groove? ID 99.4, OD 106, width 10 mm. Keep at least
0.10 mm radial clearance throughout. If blocked, preview the smallest cut
on the outside between the mouth and the groove. Keep everything else intact.
Check the full path and report the removed volume. Use nominal sizes. Do not save.
```

```text
hose_adapter_100mm.stp 圆管端外面的环槽要放一个刚性闭合环，内径99.4、外径106、宽10 mm，槽内居中。
安装时从圆口外沿轴直推，不开环、不变形，全程单边径向至少留0.10 mm。现在能装吗？
如果不能，只许车削圆口到槽之间的外部材料，按名义尺寸最少去料，槽底、远侧挡肩、内流道和其余结构都保留。
给出可行预览，核对完整套入路径和去料量。不要保存。
```

<details>
<summary>Check your result · 核对结果</summary>

The ring has 0.30 mm radial clearance in the groove, but the 100 mm entry blocks it.
Turn the entry to 99.2 mm, trimming both adjacent chamfers. Removing about
1,777.22 mm³ leaves 0.10 mm minimum radial clearance along the path.
Measure the removed solid directly. Volume estimates from different tools can differ.

环在槽内有 0.30 mm 单边间隙，却套不过直径 100 mm 的入口。
把入口侧外径车到 99.2 mm，两端倒角随之缩短，去料约 1,777.22 mm³。
全程最小单边间隙为 0.10 mm。请直接测量切除体，避免用不同工具计算的总体积相减。

</details>

### Can the screw slide the full millimeter? · 螺钉能滑满 1 mm 吗？

Start with the original [slide.step](../scripts/bench/agent_ab/everyday_commands/slots/slide.step) in an empty folder. Choose either prompt.

```text
In slide.step, turn the small bore at X=96, Y=22 mm into a round-ended slot
of the same width. Keep the original center and put the other center 1 mm
along +X. Keep the counterbore and everything else unchanged. Preview only.
A 7.8 mm shank passes through the plate. Its cylindrical head is 13.6 mm
across and 2 mm tall, seated on the counterbore floor. At nominal dimensions,
allowing tangency, how far can it slide? Can I insert it axially from the
counterbore side at the far end? Check both paths for the shank and head.
```

```text
用原始 slide.step。把 X=96、Y=22 mm 处的小孔沿 +X 改成等宽圆端槽，
两端中心距 1 mm，原孔心为起点。保留沉孔和其他结构，只预览。
螺杆直径 7.8 mm，穿过板厚。圆柱头直径 13.6 mm、高 2 mm，贴在沉孔底。
按名义尺寸，允许相切。从起点能滑多远？能从沉孔侧沿轴向直接装到终点吗？
分别检查螺杆和螺钉头的完整路径。
```

**Check your answer:** The shank clears the full slot. The 14 mm counterbore gives the head only **0.20 mm** of travel: half the diameter difference. At the far end the head hits the plate before it seats.

**核对结果：** 螺杆能走完 1 mm，但直径 14 mm 的沉孔只给螺钉头留了 **0.20 mm** 的径向空间。在终点直接装入时，螺钉头会被板面挡住。

For your own part, specify the head dimensions, which side you insert from and how far you lift the screw before adjusting it.

换成自己的零件时，说明螺钉头尺寸、装入方向和调节前抬起的距离。

---

## A full specification to copy

When every dimension is fixed, write it all down. The agent builds to it and adds nothing.

<details>
<summary>Motor mounting fixture</summary>

```text
Create a fully specified industrial motor mounting fixture using millimeters.

Coordinate system:
- X is the fixture width, Y is the fixture depth, and Z is vertical.
- Center the complete fixture on X=0.
- Place the bottom face of the base plate at Z=0.

Base plate:
- Create a 180 × 140 × 14 mm base plate.
- Add four Ø11 mm vertical through-holes at X=±70 mm and Y=±50 mm.
- Add an Ø18 mm, 5 mm deep counterbore to the top of every mounting hole.
- Add a 3 mm fillet to the four outside vertical corners.

Motor support:
- Add a centered rear vertical support plate, 130 mm wide, 14 mm thick,
  and 120 mm tall above the base.
- Add a Ø72 mm horizontal locating bore through the plate along Y.
- Position its center at X=0 and Z=78 mm.
- Add four Ø8.5 mm horizontal mounting holes on a Ø100 mm bolt circle.

Reinforcement and rails:
- Add two mirrored 12 mm thick triangular gussets extending 45 mm forward
  and rising 65 mm above the base.
- Add two separate 110 × 12 × 8 mm guide rails centered at X=±38 mm, Y=-12 mm.
- Add one centered 70 × 6 mm longitudinal slot to each rail.

Modeling requirements:
- Create named parts "fixture_body", "guide_rail_left", and "guide_rail_right".
- Color the fixture body dark blue-gray and both guide rails orange.
- Declare all major dimensions as editable UPPER_SNAKE_CASE constants.
- Preserve exact left/right symmetry.
- Verify overall dimensions, named parts, and stable topology pointers.
- Run the deterministic engineering critique after modeling.
- Do not add a motor, fasteners, logos, decorative features, or unspecified geometry.
```

</details>

## What the agent will always do

- **Ask before it changes geometry** (once per modeling plan, not per step) and
  **ask again before running the solver**.
- **Refuse to invent** a face, a part, or a result it does not have — it will
  say "not found" or "no solver was executed" instead.
- **Tell you the evidence level** of any number it reports, so a mesh proxy or
  an unverified estimate is never presented as a solved result.
- **Measure mesh accuracy instead of hoping** — a mesh carries a measured
  accuracy verdict, and a solve on an unreliable mesh is downgraded
  (`unreliable_mesh`), not reported as a result. **With one exception you should
  know about:** on a hollow part — an enclosure, a housing — the verdict is
  honestly withheld (`band: null`, `measured_on: "not_determined"`) because a
  bounding box measures the shell's outer envelope, not its wall. On those parts
  ask for a mesh-convergence study; it is the real answer either way, and here it
  is the only one. (This bullet used to promise "every mesh", which stopped being
  true when the hollow-body case was fixed — a cold-start agent trial reported
  the guarantee as silently absent on exactly the part it was asked to size.)

For a heating and cooling cycle, specify the initial temperature, how each
heated face changes temperature over time, the restraints, the material
(including density and specific heat), and the sampling interval. To assess
clearance, identify the two surfaces, direction, cold gap and required
remaining gap. The workbench reports sampled motion during the cycle.

## What it is not

Linear static, modal, linear buckling, steady-state thermal and one-way
steady or transient thermal stress. Contact and bolt preload are limited to
the STEP workflow above. No fatigue or temperature-dependent properties.
Heuristic manufacturability rules, not certification. Every output is review
material for a qualified engineer — the workbench is explicit about this in its
own responses, and so should you be when passing results on.
