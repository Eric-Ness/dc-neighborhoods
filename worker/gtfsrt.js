// Reads stop arrivals out of a GTFS-Realtime TripUpdates feed (protobuf), without a protobuf library.
//
// WMATA's whole-system bus feed is ~600 KB. To stay cheap on Worker CPU, the top level is walked by length
// prefixes only, and an entity is decoded field by field only if its bytes contain one of the wanted stop ids.
// Field numbers are from gtfs-realtime.proto:
//   FeedMessage { 1 header { 3 timestamp }, 2 entity[] }
//   FeedEntity { 3 trip_update }
//   TripUpdate { 1 trip { 5 route_id, 6 direction_id }, 2 stop_time_update[], 3 vehicle { 1 id } }
//   StopTimeUpdate { 2 arrival { 2 time }, 3 departure { 2 time }, 4 stop_id, 5 schedule_relationship }

function fields(buf) {
  const out = new Map();
  let i = 0;
  const varint = () => {
    let value = 0, scale = 1;
    for (;;) {
      const b = buf[i++];
      value += (b & 127) * scale; // multiply, not shift: timestamps pass 32 bits
      if (b < 128) return value;
      scale *= 128;
    }
  };
  while (i < buf.length) {
    const key = varint();
    const field = Math.floor(key / 8);
    let value;
    switch (key & 7) {
      case 0: value = varint(); break;
      case 2: { const n = varint(); value = buf.subarray(i, i + n); i += n; break; }
      case 1: value = buf.subarray(i, i + 8); i += 8; break;
      case 5: value = buf.subarray(i, i + 4); i += 4; break;
      default: throw new Error(`Unsupported protobuf wire type ${key & 7}`);
    }
    const list = out.get(field);
    if (list) list.push(value); else out.set(field, [value]);
  }
  return out;
}

const decoder = new TextDecoder();
const first = (f, n) => f.get(n)?.[0];
const str = (f, n) => { const b = first(f, n); return b ? decoder.decode(b) : ""; };

function contains(hay, needle) {
  outer: for (let i = hay.indexOf(needle[0]); i !== -1 && i <= hay.length - needle.length; i = hay.indexOf(needle[0], i + 1)) {
    for (let j = 1; j < needle.length; j++) if (hay[i + j] !== needle[j]) continue outer;
    return true;
  }
  return false;
}

/**
 * Arrivals at each of `stopIds` in a TripUpdates feed.
 * Returns { feedTime (Unix s), byStop: Map(stopId -> [{ route, direction (0/1), vehicle, time (Unix s) }]) }.
 */
export function stopArrivals(feed, stopIds) {
  const top = fields(feed);
  const header = first(top, 1);
  const feedTime = (header && first(fields(header), 3)) || 0;
  const encoder = new TextEncoder();
  const needles = stopIds.map((id) => encoder.encode(id));
  const want = new Set(stopIds);
  const byStop = new Map(stopIds.map((id) => [id, []]));

  for (const entity of top.get(2) || []) {
    if (!needles.some((n) => contains(entity, n))) continue;
    const tuBytes = first(fields(entity), 3);
    if (!tuBytes) continue;
    const tu = fields(tuBytes);
    const trip = first(tu, 1);
    const vehicle = first(tu, 3);
    const tripF = trip ? fields(trip) : new Map();
    const route = str(tripF, 5);
    const direction = first(tripF, 6) ?? -1;
    const vehicleId = vehicle ? str(fields(vehicle), 1) : "";
    for (const update of tu.get(2) || []) {
      const stu = fields(update);
      const stop = str(stu, 4);
      if (!want.has(stop)) continue;
      if ((first(stu, 5) || 0) !== 0) continue; // SKIPPED or NO_DATA: not a real arrival
      const event = first(stu, 2) || first(stu, 3);
      const time = event && first(fields(event), 2);
      if (time) byStop.get(stop).push({ route, direction, vehicle: vehicleId, time });
    }
  }
  return { feedTime, byStop };
}
