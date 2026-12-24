// Blu-ray presentation graphics. Keep compressed object fragments until their cue is visible.
window.parsePGS = function (buffer, canvas) {
  const data = new DataView(buffer), bytes = new Uint8Array(buffer);
  const u16 = i => data.getUint16(i);
  const palettes = new Map(), objects = new Map(), cues = [];
  let frame;
  for (let pos = 0; pos + 13 <= bytes.length;) {
    if (u16(pos) !== 0x5047) throw Error("Invalid SUP header");
    const time = data.getUint32(pos + 2) / 90000, type = bytes[pos + 10];
    const p = pos + 13, end = p + u16(pos + 11);
    if (end > bytes.length) throw Error("Truncated subtitle");
    if (type === 0x16) {
      if (bytes[p+7] & 128) { palettes.clear(); objects.clear(); }
      frame = {time, w:u16(p), h:u16(p+2), palette:bytes[p+9], items:[]};
      let offset = p + 11;
      for (let n = bytes[p+10]; n && offset + 8 <= end; n--) {
        frame.items.push({id:u16(offset), x:u16(offset+4), y:u16(offset+6)});
        offset += bytes[offset+3] & 128 ? 16 : 8;
      }
    } else if (type === 0x14) {
      const colors = palettes.get(bytes[p])?.slice() || new Uint8ClampedArray(1024);
      for (let j = p + 2; j + 5 <= end; j += 5) {
        const y = 1.164 * (bytes[j+1] - 16), cr = bytes[j+2] - 128, cb = bytes[j+3] - 128;
        colors.set([y + 1.793*cr, y - .533*cr - .213*cb, y + 2.112*cb, bytes[j+4]], bytes[j]*4);
      }
      palettes.set(bytes[p], colors);
    } else if (type === 0x15) {
      const id = u16(p), first = bytes[p+3] & 128;
      if (first) objects.set(id, {w:u16(p+7), h:u16(p+9), parts:[]});
      objects.get(id)?.parts.push(bytes.subarray(p + (first ? 11 : 4), end));
    } else if (type === 128 && frame) {
      frame.colors = palettes.get(frame.palette);
      for (const item of frame.items) item.sprite = objects.get(item.id);
      cues.push(frame);
      frame = null;
    }
    pos = end;
  }
  if (!cues.length) throw Error("Missing subtitles");
  const ctx = canvas.getContext("2d");
  function draw({sprite, x, y}, colors) {
    if (!sprite || !colors) return;
    const {w, h, parts} = sprite;
    if (!w || !h || w > 4096 || h > 2160) return;
    const image = ctx.createImageData(w, h);
    const pixels = new Uint32Array(image.data.buffer), palette = new Uint32Array(colors.buffer);
    let part = 0, index = 0;
    function read() {
      while (part < parts.length && index >= parts[part].length) {part++; index = 0;}
      return parts[part]?.[index++];
    }
    let col = 0, row = 0;
    while (row < h) {
      let id = read(), count = 1;
      if (id === undefined) break;
      if (id === 0) {
        const flags = read();
        if (!flags) {row++; col = 0; continue;}
        count = flags & 63;
        if (flags & 64) count = count*256 + read();
        if (flags & 128) id = read();
      }
      pixels.fill(palette[id], row*w + col, row*w + Math.min(w, col + count));
      col += count;
    }
    ctx.putImageData(image, x, y);
  }
  let previous;
  return time => {
    let a = 0, b = cues.length;
    while (a < b) {
      const mid = (a+b) >>> 1;
      if (cues[mid].time <= time) a = mid+1; else b = mid;
    }
    const cue = cues[a-1];
    if (cue === previous) return;
    previous = cue;
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    if (!cue || !cue.w || !cue.h || cue.w > 4096 || cue.h > 2160) return;
    canvas.width = cue.w;
    canvas.height = cue.h;
    for (const item of cue.items) draw(item, cue.colors);
  };
};
