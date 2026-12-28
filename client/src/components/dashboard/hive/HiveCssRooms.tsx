import type { CSSProperties } from "react";

import type { FloorDoor, FloorRoom } from "../../../lib/hive/layouts";

interface HiveCssRoomsProps {
  rooms: FloorRoom[];
  doors: FloorDoor[];
  map: { width: number; height: number };
}

type Rect = { x: number; y: number; w: number; h: number };
type Map2D = { width: number; height: number };

function rectStyle(rect: Rect, map: Map2D): CSSProperties {
  return {
    left: `${(rect.x / map.width) * 100}%`,
    top: `${(rect.y / map.height) * 100}%`,
    width: `${(rect.w / map.width) * 100}%`,
    height: `${(rect.h / map.height) * 100}%`,
  };
}

/**
 * Draws the floor plan — walled rooms and doorways — from layout data, for a skin with
 * rooms and no baked scenery.
 *
 * The desk and furniture art is gone: lg-hive-office-2786 deleted the LimeZu prop crops
 * it drew, and `lg-hive-floor-2922` rebuilds this layer as a tile map. The desk and prop
 * rectangles stay in the layout as collision and placement data.
 */
export function HiveCssRooms({ rooms, doors, map }: HiveCssRoomsProps) {
  if (!rooms.length) return null;

  return (
    <div className="hive-css__rooms" aria-hidden>
      {rooms.map((room) => (
        <div
          key={room.id}
          className={`hive-css__room hive-css__room--${room.kind}`}
          data-testid={`hive-room-${room.id}`}
          style={rectStyle(room, map)}
        >
          <span className="hive-css__room-name">{room.label}</span>
        </div>
      ))}

      {/* Punched over the wall band so a doorway reads as a gap, not a hole. */}
      {doors.map((door, i) => (
        <div
          key={`door-${door.x}-${door.y}-${i}`}
          className="hive-css__door"
          data-testid="hive-door"
          style={rectStyle(door, map)}
        />
      ))}
    </div>
  );
}
