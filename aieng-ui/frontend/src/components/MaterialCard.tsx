import type { ReactNode } from "react";

import type { Material } from "../types/materials";

type MaterialCardProps = {
  material: Material;
  selected: boolean;
  onSelect: (material: Material) => void;
  /** Actions for the selected material. */
  children?: ReactNode;
};

/** One line per material; the selected one opens to its properties and actions. */
export function MaterialCard({ material, selected, onSelect, children }: MaterialCardProps) {
  const p = material.properties;
  return (
    <li className={selected ? "lib-row is-open" : "lib-row"}>
      <button type="button" className="lib-row-head" aria-expanded={selected} title={material.description ?? undefined} onClick={() => onSelect(material)}>
        <span className="wb-ellipsis">{material.name}</span>
        <span className="wb-num">{p.yield_strength_mpa.toLocaleString("en-US")}</span>
        <span className="wb-num">{p.density_kg_m3.toLocaleString("en-US")}</span>
      </button>
      {selected && (
        <div className="lib-row-body">
          {material.description && <p>{material.description}</p>}
          <dl>
            <dt>Category</dt><dd>{material.category}</dd>
            <dt>Young's modulus</dt><dd>{p.youngs_modulus_mpa.toLocaleString("en-US")} MPa</dd>
            <dt>Poisson's ratio</dt><dd>{p.poisson_ratio}</dd>
          </dl>
          {children}
        </div>
      )}
    </li>
  );
}
