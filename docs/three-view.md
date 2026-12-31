# From a solid to three views and back

Use the workbench Python environment with CAD dependencies. From a source checkout, run the commands in `aieng-ui/backend`. The output directory must be new.

## Start with a solid

Ask your agent to run `cad.generate_drawing` for the current model. Choose first- or third-angle projection and check the PDF, DXF and any `not_dimensioned` items. Keep the DXF for reconstruction. [Forward tests](../aieng-ui/backend/tests/test_drawings.py) cover drawing updates and interrupted holes.

## Start with a drawing

For a dimensioned workbench DXF:

```sh
python -m app.drawing_reconstruction part.dxf rebuilt
```

For an independent model-space DXF, supply its known projection:

```sh
python -m app.drawing_reconstruction stock.dxf rebuilt --projection third_angle
```

A match writes `model.step` and editable build123d source `model.py`. Parameters use millimetres from the minimum XYZ corner. Edit the parameters and rebuild before checking dimensions again. The STEP is a snapshot. A rejection gives a reason. Resolve missing or conflicting measurements with the drawing owner.

| Input | Tested scope |
|---|---|
| Workbench DXF | Rectangular stock, one full-depth end step, separate vertical through holes with explicit depth evidence. Reopened STEP and compared projections, hidden lines, dimensions and hole callouts. |
| Independent DXF | 1:1 mm, continuous axis-aligned outlines and measured decimal linear dimensions. Front at left, side at right, top above for third angle or below for first. Use a block or a single step visible without hidden edges. Other annotations and holes are outside this path. |

[Regression tests](../aieng-ui/backend/tests/test_drawing_reconstruction.py) cover both projection conventions, an edited height and ambiguous inputs. In a separate trial, two held-out workbench drawings and an independently authored ezdxf block reproduced the reference solids with zero volume in both Boolean differences. A 93 mm span labeled 9300 was refused. These trials used OpenCASCADE, without a commercial CAD viewer.

The result is a candidate consistent with the supported views. It cannot establish the original feature history, tolerances or unseen cavities. No scan, raster PDF or arbitrary DWG import.

## Can an agent rebuild a part from a PDF?

Three independent agents each saw one SolidWorks sheet and wrote editable Python models using OCP or CadQuery. All three changed a dimension successfully. Only the claw showed no resolved shape difference. This trial used agent-written scripts outside the DXF command.

| Part | Checked edit (mm) | Difference from the reference |
|---|---|---|
| Body ([drawing](https://github.com/HosseinKharazmi85/Lego-Solid-Part/blob/728d41a018b8d77c0d441253287f86f707b339a2/LEGO/Drawing/Body.pdf), [part](https://github.com/HosseinKharazmi85/Lego-Solid-Part/blob/728d41a018b8d77c0d441253287f86f707b339a2/LEGO/Parts/Body.STEP)) | Post height 6 to 7 | The two ports used the printed R0.88. The STEP used R0.875. The rebuild lacked 0.063 mm³ of material. |
| Moving jaw ([drawing](https://github.com/Amir-souhail/Mechanical-Bench-Vise/blob/fb6590c09e9d1622e94a2e3e5df06b48a8dc03ae/Moveable%20Jaw.pdf), [part](https://github.com/Amir-souhail/Mechanical-Bench-Vise/blob/fb6590c09e9d1622e94a2e3e5df06b48a8dc03ae/Moveable%20Jaw.SLDPRT)) | Bore diameter 19.05 to 20 | The envelope matched, but flat drill ends replaced cones and rear hole centres differed in height by 0.14 mm. About 71 mm³ missing and 611 mm³ extra. |
| Claw ([drawing](https://github.com/HosseinKharazmi85/Lego-Solid-Part/blob/728d41a018b8d77c0d441253287f86f707b339a2/LEGO/Drawing/Claw.pdf), [part](https://github.com/HosseinKharazmi85/Lego-Solid-Part/blob/728d41a018b8d77c0d441253287f86f707b339a2/LEGO/Parts/Claw.STEP)) | Pin length 5 to 6 | Both cuts were empty. The agent inferred the unmarked 5 mm length from the view scale. Confirm it before use. |

After the agents submitted their models, a separate reviewer reopened all nine STEP files as valid single solids. Each edit changed only the intended region. The reviewer aligned feature datums by rotation and translation, then cut each solid from the other in OpenCASCADE. The body and claw references were the authors' STEP files. For the jaw, the reviewer used a cadmpeg 0.7.19 conversion of the SLDPRT. Whole-part cuts failed consistency checks, so the jaw estimates combine cuts with numerical integration across the crown. No commercial CAD application was used.
