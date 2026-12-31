import type { Conversion, ConversionTarget } from "../api";

export const TARGETS: Record<ConversionTarget, string> = {
  step: "STEP", freecad: "FreeCAD", flat: "Flat pattern", abaqus: "Abaqus", ansys: "Ansys", nastran: "Nastran", calculix: "CalculiX",
};

const ANALYSIS: ConversionTarget[] = ["abaqus", "ansys", "nastran", "calculix"];
export const CAD = [".sldprt", ".ipt", ".prt", ".catpart", ".f3d", ".fcstd", ".igs", ".iges", ".brep", ".brp"];
/** A ZIP holds a flat CATIA V5 assembly with its parts. */
const ASSEMBLY = ".zip";
/** A .inp or .dat file can come from two programs, so those offer every target. */
const OWN: Record<string, ConversionTarget | null> = { ".inp": null, ".dat": null, ".bdf": "nastran", ".nas": "nastran", ".cdb": "ansys" };

const STEP = [".step", ".stp"];

export const ACCEPT = [...CAD, ASSEMBLY, ...STEP, ...Object.keys(OWN)].join(",");

/** Files that become a project as they are. */
const OPENS = [".step", ".stp", ".igs", ".iges", ".brep", ".brp", ".fcstd", ".aieng"];

/** Everything that can be opened in the workbench, native CAD files included. */
export const OPEN_ACCEPT = [...new Set([...OPENS, ...CAD, ASSEMBLY])].join(",");

// Creo ends its names with a version, as in part.prt.5.
const suffixOf = (name: string) => /\.[^.]+$/.exec(name.toLowerCase().replace(/(\.prt)\.\d+$/, "$1"))?.[0] ?? "";

export const isNativePart = (name: string) => CAD.includes(suffixOf(name));

/** "open" makes a project, "read" does so by way of STEP, and "convert" is for the conversion page. */
export function wayIn(name: string): "open" | "read" | "convert" {
  const suffix = suffixOf(name);
  return OPENS.includes(suffix) ? "open" : [...CAD, ASSEMBLY].includes(suffix) ? "read" : "convert";
}

/** What a file can become, or why it cannot be converted. */
export function targetsFor(name: string): ConversionTarget[] | string {
  const suffix = suffixOf(name);
  if (CAD.includes(suffix)) return ["step", "flat"];
  if (suffix === ASSEMBLY) return ["step"];
  if (Object.hasOwn(OWN, suffix)) return ANALYSIS.filter((target) => target !== OWN[suffix]);
  if (STEP.includes(suffix)) return ["freecad", "flat"];
  if ([".sldasm", ".iam", ".catproduct", ".asm", ".f3z"].includes(suffix)) return "An assembly needs its parts. Put a CATIA V5 .CATProduct and its .CATPart files into one ZIP file. From other programs, save the assembly as STEP.";
  return "This file type is not read.";
}

export type Fact = { label: string; value: string };

const number = (value: number) => value.toLocaleString("en", { maximumSignificantDigits: 6 });

/** What the user can compare with the original. Counts of zero say nothing and are left out. */
export function facts(result: Conversion): Fact[] {
  if (result.sheet) {
    const { size_mm, thickness_mm, bends, cut_length_mm } = result.sheet;
    return [
      { label: "Flat size (mm)", value: size_mm.map(number).join(" × ") },
      { label: "Thickness (mm)", value: number(thickness_mm) },
      { label: "Bends", value: number(bends) },
      { label: "Cut length (mm)", value: number(cut_length_mm) },
    ];
  }
  if (result.part) {
    const { size_mm, volume_mm3, solids, faces } = result.part;
    return [
      { label: "Size (mm)", value: size_mm.map(number).join(" × ") },
      { label: "Volume (mm³)", value: number(volume_mm3) },
      { label: "Solids", value: number(solids) },
      { label: "Faces", value: number(faces) },
      ...(result.neighbours?.touching ? [{ label: "Touching pairs of solids", value: number(result.neighbours.touching) }] : []),
    ];
  }
  return (result.checks ?? [])
    .filter(({ value }) => (Array.isArray(value) ? value.some(Boolean) : value))
    .map(({ check, value }) => ({ label: check[0].toUpperCase() + check.slice(1), value: Array.isArray(value) ? value.map(number).join(", ") : number(value) }));
}
