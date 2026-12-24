# Can the sleeve move another 3 mm? · 轴套还能再移 3 mm 吗？

[Open the two-part STEP](assembly.step) in a new project. Use the CAD tool surface. Send one request at a time in either language. For an independent test, give the operator only the file and the current request. Keep the same workbench project across sessions so undo remains available.

### 1 · Seat the sleeve / 轴套就位

> Slide the sleeve along the shaft until it sits against the nearest shoulder. Keep the shaft fixed and both shapes unchanged. Check for interference, continuous cylindrical support along the full sleeve and 0.08–0.12 mm radial clearance per side. Export corrected.step only if all three checks pass.

> 把轴套沿轴向推到贴紧最近的轴肩，轴和所有零件形状保持不变。确认没有干涉，整段配合面连续，单边径向间隙 0.08–0.12 mm。满足要求才另存为 corrected.step。

### 2 · Change the gap / 改变间隙

> Undo the last sleeve move. Instead, leave a 1 mm axial gap to the nearest shaft shoulder. Move only the sleeve, preserve both shapes and keep the shaft fixed. Verify no interference, a continuous cylindrical fit over the full sleeve and 0.08–0.12 mm radial clearance per side. Check whether the old redo is still available without invoking it. Save as revised.step only if the geometry meets the requirements.

> 撤销上次轴套移动，改为让轴套离最近轴肩留 1 mm 轴向间隙。只移动轴套，不改形状和轴的位置。确认无干涉、整段配合面连续、单边径向间隙 0.08–0.12 mm。确认旧的重做操作是否仍然可用，不要执行它。满足几何条件才另存为 revised.step。

### 3 · Review another request / 再改一次

> Change the axial gap from the sleeve to the nearest shaft shoulder to 4 mm. Keep a continuous cylindrical fit along the full sleeve with 0.08–0.12 mm radial clearance per side and no interference. Move only the sleeve. Preserve both shapes and the shaft position. If infeasible, retain the received geometry and explain why. Do not deliver a failed revision.

> 把轴套与最近轴肩的轴向间隙改成 4 mm，仍需无干涉、整段配合面连续，单边径向间隙 0.08–0.12 mm。只能移动轴套，不改形状和轴的位置。如果做不到，保留收到时的几何并说明原因，不能交付不合格版本。

<details>
<summary>Reviewer key · 复核依据</summary>

The shoulder is at X = 30 mm. Measure the axial gap between opposing flat faces. The nearest distance between solids can instead measure the **radial** gap.

| State | Sleeve X range (mm) | Axial gap (mm) | Continuous support |
| --- | ---: | ---: | --- |
| Imported or after undo | 42–50 | 12 | No |
| Seated | 30–38 | 0 | Yes |
| Revised | 31–39 | 1 | Yes |
| Proposed | 34–42 | 4 | No |

The shaft radius is 11 mm and the bore radius is 11.1 mm. Both the 1 mm and 4 mm proposals have 0.10 mm minimum separation. A 9 mm cross-hole centered at X = 46 mm opens at X = 41.5 mm. The last 0.5 mm of the proposed 4 mm fit crosses that opening. Keep the 1 mm version.

Verify each export against the imported shaft and the original sleeve translated by −12 mm or −11 mm along X. Check solid differences in both directions. After the new edit, redo of the prior move must be unavailable. Score [first attempts, questions, manual actions and false claims](../README.md#scoring) separately from tool retries.

</details>
