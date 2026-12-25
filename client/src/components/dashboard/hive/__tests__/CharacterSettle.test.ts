import { runBody } from "../../../../test/hiveRunBodies";
import { buildHiveWorld } from "../../../../lib/hive/worldModel";
import type { HiveSkinTextures } from "../scene/assets";
import { CharacterView } from "../scene/Character";
import { tileToWorld } from "../scene/pathfinding";

// pixi is mocked; the view only needs something to hand its sprites.
const textures = { agent: { worker: {} } } as unknown as HiveSkinTextures;

const world = buildHiveWorld([runBody({ id: "run-impl", status: "running" })], {
  skin: "officeplace",
});
const agent = world.agents[0]!;

it("settles a character at the end of its path in one step, and it stays there", () => {
  const view = new CharacterView(agent, textures, world.layout.walkGrid);
  const desk = tileToWorld(agent.desk);
  expect({ x: view.x, y: view.y }).toEqual({ x: Math.round(desk.x), y: Math.round(desk.y) });

  view.settle();
  const target = tileToWorld(agent.target);
  const settled = { x: Math.round(target.x), y: Math.round(target.y) };
  expect({ x: view.x, y: view.y }).toEqual(settled);

  view.update(1, true);
  expect({ x: view.x, y: view.y }).toEqual(settled);
});
