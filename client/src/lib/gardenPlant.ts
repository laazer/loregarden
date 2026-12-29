/** Main's tree: where a landing's leaf sits in the crown. */

export interface PlantNode {
  x: number;
  y: number;
}

export interface CanopyLeaf extends PlantNode {
  turn: number;
}

/** The angle a real plant sets between leaves, so none ever lands on another. */
const GOLDEN_ANGLE = 137.508;
/** Past this many the crown is full; the caption carries the exact number. */
export const CANOPY_MAX = 48;

/**
 * The tree's leaves, one per landing, spiralling out from the crown's middle.
 * A leaf's place follows from its index, so a new landing adds one at the edge.
 * `capacity` is how many fill the crown.
 */
export function canopyLeaves(count: number, centre: PlantNode, spread: number, capacity = CANOPY_MAX): CanopyLeaf[] {
  return Array.from({ length: Math.min(count, capacity) }, (_, index) => {
    const radius = spread * Math.sqrt((index + 0.6) / capacity);
    const angle = (index * GOLDEN_ANGLE * Math.PI) / 180;
    return {
      x: centre.x + radius * Math.cos(angle) * 1.2,
      y: centre.y + radius * Math.sin(angle) * 0.82,
      turn: ((index * GOLDEN_ANGLE) % 70) - 50,
    };
  });
}
