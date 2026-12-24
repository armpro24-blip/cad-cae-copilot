# How far can you extend the slots?

[Open the original STEP](slide.step) and choose **Download raw file**. Put just `slide.step` in a fresh workbench folder. Give your agent one of the prompts below. This synthetic plate needs a CAD backend and no solver.

> undefined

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
