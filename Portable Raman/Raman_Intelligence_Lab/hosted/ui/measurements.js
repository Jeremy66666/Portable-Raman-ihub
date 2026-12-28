/* Read the frozen V2.2 scans. No connection to the instrument or a local server. */
(() => {
  "use strict";
  const scans = new Map();
  let catalogRequest;

  async function get(path) {
    const response = await fetch(path);
    if(response.status===401){location.replace("/login");throw Error("Session expired.")}
    if (!response.ok) throw Error("The saved scan could not be loaded. Please try again.");
    return response;
  }

  function catalog() {
    if (!catalogRequest) {
      catalogRequest = get("/data/catalog.json").then(r => r.json()).then(rows => {
        if (!Array.isArray(rows) || rows.length !== 15 ||
            rows.some(row => row.points !== 400 || !row.training)) {
          throw Error("The training catalog is incomplete.");
        }
        return rows;
      }).catch(e => { catalogRequest = null; throw e; });
    }
    return catalogRequest;
  }

  async function readScan(id) {
    const response = await get("/data/" + encodeURIComponent(id) + ".bin");
    const input = await response.arrayBuffer();
    const packed = new DataView(input);
    // A host may also have decompressed the gzip payload during transport.
    const buffer = packed.getUint16(0) === 0x1f8b
      ? await new Response(new Blob([input]).stream().pipeThrough(new DecompressionStream("gzip"))).arrayBuffer()
      : input;
    const view = new DataView(buffer);
    if (view.getUint32(0) !== 0x52494c31) throw Error("Unrecognized scan format.");
    const size = view.getUint32(4, true);
    const header = JSON.parse(new TextDecoder().decode(new Uint8Array(buffer, 8, size)));
    const { mapping, metadata, dark_count, dark_idx, x, grid } = header;
    const count = metadata.length, pixels = x.length, bins = grid.length;
    const darkOffset = 8 + size;
    const rawOffset = darkOffset + dark_count * pixels * 2;
    const baselineOffset = rawOffset + count * pixels * 2;
    if (mapping.session !== id || count !== 400 || mapping.points.length !== count ||
        pixels !== 2048 || bins !== 1436 || baselineOffset + count * bins * 4 !== view.byteLength ||
        dark_idx.length !== count || dark_idx.some(i => !Number.isInteger(i) || i < 0 || i >= dark_count)) {
      throw Error("The saved scan is incomplete.");
    }
    const counts = offset => Array.from({length:pixels}, (_, j) => view.getUint16(offset + j*2, true));
    return {
      mapping,
      point(i) {
        const raw = counts(rawOffset + i*pixels*2);
        const dark = counts(darkOffset + dark_idx[i]*pixels*2);
        const corrected = raw.map((v, j) => v - dark[j]);
        const aligned = Array.from({length:bins}, (_, j) => view.getFloat32(baselineOffset + (i*bins+j)*4, true));
        // Round the same intermediate values as NumPy's float32 min-max transform.
        const low = Math.min(...aligned), span = Math.fround(Math.max(...aligned) - low);
        const normalized = aligned.map(v => Math.fround(Math.fround(v - low) / span));
        return {x, raw, dark, corrected, grid, baseline_corrected:aligned, normalized, metadata:metadata[i]};
      }
    };
  }

  async function scan(id) {
    if (!(await catalog()).some(row => row.id === id)) throw Error("Choose a saved training grid.");
    const request = scans.get(id) || readScan(id);
    scans.delete(id);
    scans.set(id, request);
    if (scans.size > 2) scans.delete(scans.keys().next().value);
    try { return await request; }
    catch (e) {
      if (scans.get(id) === request) scans.delete(id);
      throw e;
    }
  }

  window.measurements = Object.freeze({
    catalog,
    async mapping(id) { return (await scan(id)).mapping; },
    async spectrum(id, point) {
      if (!Number.isInteger(point) || point < 1 || point > 400) throw Error("Choose a point from 1 to 400.");
      return (await scan(id)).point(point-1);
    }
  });
})();
