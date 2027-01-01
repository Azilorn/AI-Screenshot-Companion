'use strict';

// The AI-Screenshot-Companion page. The document format and routes are in docs/design.md.
// Objects in a layer are never changed in place: an edit replaces the object. That keeps
// undo snapshots cheap and lets the layer cache see what changed by comparing references.

const $ = (id) => document.getElementById(id);
const view = $('view');
const vctx = view.getContext('2d');
const stage = $('stage');
const editor = $('text-editor');

const FONT = 'system-ui, sans-serif';
const UNTITLED = 'Untitled sketch';
const LINE = 1.25;
const HISTORY_LIMIT = 200;
const MAX_IMAGE_BYTES = 32 * 1024 * 1024;
const QUICK_COLORS = ['#e5383b', '#f8961e', '#ffd60a', '#38b000', '#0096c7', '#3a5bd9', '#9d4edd', '#ffffff', '#000000'];
const TOOL_KEYS = { v: 'select', p: 'pen', k: 'highlight', e: 'erase', f: 'fill', l: 'line', a: 'arrow', b: 'box', o: 'ellipse', t: 'text', n: 'pin', i: 'pick', m: 'area', h: 'pan', r: 'hide' };
const SIZES = {
  pen: [1, 60, 5], highlight: [6, 100, 22], erase: [4, 160, 30], line: [1, 30, 4], arrow: [1, 30, 6], box: [1, 30, 4],
  ellipse: [1, 30, 4], text: [10, 160, 28], pin: [14, 80, 30],
};

function readStored(key, fallback) {
  try {
    const value = JSON.parse(localStorage.getItem('sketch.' + key));
    return value === null ? fallback : value;
  } catch {
    return fallback;
  }
}

function store(key, value) {
  try {
    localStorage.setItem('sketch.' + key, JSON.stringify(value));
  } catch {
    // Preferences only; drawing works without them.
  }
}

// The interface grows with the window, times the user's own setting. Sizes in style.css are
// rem. CSS pixels are measured, so Windows scaling is not counted twice.
const UI_SIZES = [80, 90, 100, 110, 125, 150, 175, 200];
let uiScale = 1;
const px = (value) => value * uiScale;

const ui = {
  uiSize: UI_SIZES.includes(readStored('uiSize', 100)) ? readStored('uiSize', 100) : 100,
  tool: 'pen',
  lastTool: 'pen',
  color: readStored('color', '#e5383b'), // color 1: left button
  color2: readStored('color2', '#ffffff'), // color 2: right button and shape fill
  slot: 1, // which of the two the picker and swatches change
  shapeStyle: readStored('shapeStyle', 'outline'),
  tolerance: readStored('tolerance', 32),
  clip: null, // {x, y, w, h, canvas} of the last copied area
  pointer: null,
  recent: readStored('recent', []),
  sizes: readStored('sizes', {}),
  pageId: null,
  layerId: null,
  selection: null, // {layerId, id}
  area: null, // {x, y, w, h}
  zoom: 1,
  panX: 0,
  panY: 0,
  fitted: true,
  space: false,
  hover: null,
  closeups: readStored('closeups', true), // whether a send of a large screenshot adds close-ups
};

function blankDoc() {
  // `named` is the title the file has, and `stamp` tells which saved state of it this is.
  // `at` tells which file it is, `readonly` why that cannot be written.
  return { id: null, title: '', named: null, stamp: null, at: null, revision: 0, notes: '', ask: null, captures: [], pages: [], readonly: null, repaired: null };
}

let doc = blankDoc();

const newId = (prefix) => prefix + Math.random().toString(36).slice(2, 10);
const page = () => doc.pages.find((p) => p.id === ui.pageId) || null;
const layer = () => (page() ? page().layers.find((l) => l.id === ui.layerId) || null : null);
const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));
const round = (v) => Math.round(v * 10) / 10;

// ---------------------------------------------------------------- images

// Keyed by the name used in the document: the server's file name for loaded pictures, or
// "local-..." for new ones. `remote` maps a sketch ID to the file name the server gave it.
const images = new Map();
let imageGeneration = 0;

function addImage(key, url, blob) {
  // `remote` is what the server called it, and `missing` the sketches whose files no longer have it.
  const entry = { key, url, blob, img: new Image(), loaded: false, remote: {}, missing: new Set() };
  entry.ready = new Promise((resolve, reject) => {
    entry.img.onload = () => {
      entry.loaded = true;
      imageGeneration += 1;
      requestRender();
      scheduleThumbs();
      resolve(entry);
    };
    entry.img.onerror = () => reject(new Error('A picture could not be loaded.'));
  });
  entry.ready.catch((error) => toast(error.message));
  entry.img.src = url;
  images.set(key, entry);
  return entry;
}

// A picture made on the page, usable at once. It is turned into a file when the sketch is saved.
function canvasImage(canvas, url = canvas.toDataURL('image/png')) {
  const key = newId('local-');
  images.set(key, { key, url, blob: null, img: canvas, loaded: true, ready: Promise.resolve(), remote: {}, missing: new Set() });
  return key;
}

function cropCanvas(source, rect) {
  const canvas = makeCanvas(rect.w, rect.h);
  canvas.getContext('2d').drawImage(source, -rect.x, -rect.y);
  return canvas;
}

const picturesReady = (pages) => Promise.all([...imageKeys(pages)].map((key) => images.get(key).ready));

// The server takes PNG, JPEG and WebP; anything else is redrawn as PNG.
async function addBlob(blob) {
  let data = blob;
  if (!['image/png', 'image/jpeg', 'image/webp'].includes(data.type)) {
    const bitmap = await createImageBitmap(data);
    const canvas = makeCanvas(bitmap.width, bitmap.height);
    canvas.getContext('2d').drawImage(bitmap, 0, 0);
    data = await canvasBlob(canvas);
  }
  if (data.size > MAX_IMAGE_BYTES) throw new Error('That picture is over 32 MB.');
  const entry = addImage(newId('local-'), URL.createObjectURL(data), data);
  await entry.ready;
  return entry;
}

function imageKeys(pages) {
  const keys = new Set();
  for (const p of pages) {
    for (const l of p.layers) {
      if (l.image) keys.add(l.image);
      for (const o of l.objects) if (o.type === 'image') keys.add(o.image);
    }
  }
  return keys;
}

// ---------------------------------------------------------------- drawing objects

function makeCanvas(width, height) {
  const canvas = document.createElement('canvas');
  canvas.width = width;
  canvas.height = height;
  return canvas;
}

function canvasBlob(canvas) {
  return new Promise((resolve, reject) => {
    canvas.toBlob((blob) => (blob ? resolve(blob) : reject(new Error('The picture could not be made.'))), 'image/png');
  });
}

const widthAt = (size, pressure) => Math.max(0.5, size * (0.4 + 1.2 * pressure));

function drawStroke(ctx, points, size, varying) {
  ctx.lineCap = 'round';
  ctx.lineJoin = 'round';
  if (points.length === 1) {
    ctx.beginPath();
    ctx.arc(points[0][0], points[0][1], (varying ? widthAt(size, points[0][2]) : size) / 2, 0, Math.PI * 2);
    ctx.fill();
    return;
  }
  // Curves run between the midpoints, with each recorded point as the control point.
  let from = points[0];
  for (let i = 1; i < points.length; i += 1) {
    const p = points[i];
    const last = i === points.length - 1;
    const next = last ? p : points[i + 1];
    const to = last ? p : [(p[0] + next[0]) / 2, (p[1] + next[1]) / 2];
    ctx.lineWidth = varying ? widthAt(size, p[2]) : size;
    ctx.beginPath();
    ctx.moveTo(from[0], from[1]);
    ctx.quadraticCurveTo(p[0], p[1], to[0], to[1]);
    ctx.stroke();
    from = to;
  }
}

// One path stroked once, so a stroke does not get darker where it crosses itself.
function drawHighlight(ctx, points, size) {
  ctx.globalAlpha = 0.4;
  ctx.lineCap = 'round';
  ctx.lineJoin = 'round';
  ctx.lineWidth = size;
  ctx.beginPath();
  if (points.length === 1) {
    ctx.arc(points[0][0], points[0][1], size / 2, 0, Math.PI * 2);
    ctx.fill();
    return;
  }
  ctx.moveTo(points[0][0], points[0][1]);
  for (let i = 1; i < points.length - 1; i += 1) {
    const p = points[i];
    ctx.quadraticCurveTo(p[0], p[1], (p[0] + points[i + 1][0]) / 2, (p[1] + points[i + 1][1]) / 2);
  }
  ctx.lineTo(points[points.length - 1][0], points[points.length - 1][1]);
  ctx.stroke();
}

const textFont = (size) => `600 ${size}px ${FONT}`;
const measureCtx = makeCanvas(1, 1).getContext('2d');

function textSize(o) {
  measureCtx.font = textFont(o.size);
  const lines = String(o.text).split('\n');
  const width = Math.max(o.size / 2, ...lines.map((line) => measureCtx.measureText(line).width));
  return { w: width, h: lines.length * o.size * LINE };
}

function isDark(hex) {
  const [r, g, b] = hexToRgb(hex) || [0, 0, 0];
  return r * 0.299 + g * 0.587 + b * 0.114 < 150;
}

// Where a pin's arrow ends. Null when there is none to see: a plain pin, or a tip inside or
// right at the number's circle. A pin with a box or a circle keeps the shape's center here, at
// any distance, so that 2.1, which knows no shapes, draws an arrow to it.
function tipOf(o) {
  if (o.x2 === undefined || (!o.shape && Math.hypot(o.x2 - o.x, o.y2 - o.y) <= o.size * 0.75)) return null;
  return { x: o.x2, y: o.y2 };
}

// A pin whose tip was dropped back on its number is a plain pin again.
function settlePin(o) {
  if (o.type !== 'pin' || tipOf(o)) return o;
  const { x2, y2, ...plain } = o;
  return plain;
}

const pinEdge = (o) => Math.max(1.5, o.size / 14); // the outline of the number and of its arrow
const pinContrast = (o) => (isDark(o.color) ? '#fff' : '#000');

// The box or circle a pin ends in: `shape`, `w` and `h` around its tip.
const shapeRect = (o) => ({ x: o.x2 - o.w / 2, y: o.y2 - o.h / 2, w: o.w, h: o.h });
const shapeLine = (o) => Math.max(2, o.size * 0.14);

// The point of the shape's outline nearest to the number, or null when the number's center is
// inside the shape.
function shapeNear(o) {
  const dx = o.x - o.x2;
  const dy = o.y - o.y2;
  const a = Math.max(o.w / 2, 0.5);
  const b = Math.max(o.h / 2, 0.5);
  if (o.shape === 'box') {
    if (Math.abs(dx) <= a && Math.abs(dy) <= b) return null;
    return { x: o.x2 + clamp(dx, -a, a), y: o.y2 + clamp(dy, -b, b) };
  }
  if ((dx / a) ** 2 + (dy / b) ** 2 <= 1) return null;
  let tx = Math.SQRT1_2;
  let ty = Math.SQRT1_2;
  for (let i = 0; i < 6; i += 1) {
    const ex = ((a * a - b * b) * tx ** 3) / a;
    const ey = ((b * b - a * a) * ty ** 3) / b;
    const r = Math.hypot(a * tx - ex, b * ty - ey);
    const q = Math.hypot(Math.abs(dx) - ex, Math.abs(dy) - ey) || 1;
    tx = clamp((((Math.abs(dx) - ex) * r) / q + ex) / a, 0, 1);
    ty = clamp((((Math.abs(dy) - ey) * r) / q + ey) / b, 0, 1);
    const t = Math.hypot(tx, ty) || 1;
    tx /= t;
    ty /= t;
  }
  return { x: o.x2 + (Math.sign(dx) || 1) * a * tx, y: o.y2 + (Math.sign(dy) || 1) * b * ty };
}

function shapePath(ctx, o) {
  const r = shapeRect(o);
  ctx.beginPath();
  if (o.shape === 'box') ctx.rect(r.x, r.y, r.w, r.h);
  else ctx.ellipse(o.x2, o.y2, r.w / 2, r.h / 2, 0, 0, Math.PI * 2);
}

// Dots from the number to the shape's outline, and the outline, each with the thin edge that
// keeps it visible on any picture.
// With `trail`, the dots alone, to the pointer: a shape that has no corner or center yet.
function drawPinShape(ctx, o) {
  const near = shapeNear(o);
  if (near) {
    const angle = Math.atan2(near.y - o.y, near.x - o.x);
    const length = Math.hypot(near.x - o.x, near.y - o.y);
    const dot = o.size * 0.07;
    ctx.lineWidth = pinEdge(o);
    ctx.strokeStyle = pinContrast(o);
    for (let d = o.size / 2 + dot + pinEdge(o) / 2; d <= length - shapeLine(o) / 2 - dot - pinEdge(o); d += o.size * 0.32) {
      ctx.beginPath();
      ctx.arc(o.x + Math.cos(angle) * d, o.y + Math.sin(angle) * d, dot, 0, Math.PI * 2);
      ctx.stroke();
      ctx.fill();
    }
  }
  if (o.trail) return;
  ctx.lineJoin = 'round';
  shapePath(ctx, o);
  ctx.lineWidth = shapeLine(o) + pinEdge(o);
  ctx.strokeStyle = pinContrast(o);
  ctx.stroke();
  ctx.lineWidth = shapeLine(o);
  ctx.strokeStyle = o.color;
  ctx.stroke();
}

// The pin with its shape: a box from its first corner to the point, in any direction, or a circle
// around its center with the point on its edge. A point on the spot itself gives the usual size.
function shaped(pin, kind, anchor, point) {
  const tiny = Math.hypot(point.x - anchor.x, point.y - anchor.y) * ui.zoom < px(8);
  let made;
  if (kind === 'box') {
    const to = tiny ? { x: anchor.x + pin.size * 4, y: anchor.y + pin.size * 3 } : point;
    made = { x2: (anchor.x + to.x) / 2, y2: (anchor.y + to.y) / 2, w: Math.max(4, Math.abs(to.x - anchor.x)), h: Math.max(4, Math.abs(to.y - anchor.y)) };
  } else {
    const across = tiny ? pin.size * 3 : Math.max(4, 2 * Math.hypot(point.x - anchor.x, point.y - anchor.y));
    made = { x2: anchor.x, y2: anchor.y, w: across, h: across };
  }
  return { ...pin, shape: kind, x2: round(made.x2), y2: round(made.y2), w: round(made.w), h: round(made.h) };
}

// A box or a circle takes three clicks: the number, the shape's first corner or center, and its
// size. The number is on the page from the first click; the shape only from the third, and until
// then it is a preview that nothing saves or sends.
let shapeWait = null; // {pageId, layerId, object, kind, at, anchor}

// What the preview shows with the pointer at `point`.
function shapePreview(wait, point) {
  if (!point) return wait.object;
  if (wait.anchor) return shaped(wait.object, wait.kind, wait.anchor, point);
  return { ...wait.object, shape: wait.kind, x2: point.x, y2: point.y, w: 0, h: 0, trail: true };
}

function shaping() {
  const wait = shapeWait;
  const p = wait && page();
  const l = p && p.id === wait.pageId && p.layers.find((x) => x.id === wait.layerId);
  const still = l && ui.tool === 'pin' && l.visible && !l.locked && l.objects.includes(wait.object)
    && undoStack[undoStack.length - 1] === wait.at;
  return still ? { ...wait, layer: l } : null;
}

// Round dots from the number's circle to an arrowhead whose outline ends exactly on the tip.
function drawPinArrow(ctx, o, tip) {
  const angle = Math.atan2(tip.y - o.y, tip.x - o.x);
  const length = Math.hypot(tip.x - o.x, tip.y - o.y);
  const dot = o.size * 0.07;
  const head = o.size * 0.5;
  const spread = 0.45;
  ctx.lineWidth = pinEdge(o);
  ctx.strokeStyle = pinContrast(o);
  const paint = () => {
    ctx.stroke(); // the fill covers the inner half
    ctx.fill();
  };
  for (let d = o.size / 2 + dot + pinEdge(o) / 2; d <= length - head - dot; d += o.size * 0.32) {
    ctx.beginPath();
    ctx.arc(o.x + Math.cos(angle) * d, o.y + Math.sin(angle) * d, dot, 0, Math.PI * 2);
    paint();
  }
  const back = pinEdge(o) / 2 / Math.sin(spread);
  const x = tip.x - Math.cos(angle) * back;
  const y = tip.y - Math.sin(angle) * back;
  ctx.beginPath();
  ctx.moveTo(x, y);
  for (const side of [-1, 1]) ctx.lineTo(x - Math.cos(angle + side * spread) * head, y - Math.sin(angle + side * spread) * head);
  ctx.closePath();
  paint();
}

function drawObject(ctx, o) {
  ctx.save();
  ctx.strokeStyle = o.color || '#000';
  ctx.fillStyle = o.color || '#000';
  ctx.lineWidth = o.size;
  if (o.type === 'pen') {
    drawStroke(ctx, o.points, o.size, true);
  } else if (o.type === 'highlight') {
    drawHighlight(ctx, o.points, o.size);
  } else if (o.type === 'erase') {
    ctx.globalCompositeOperation = 'destination-out';
    ctx.strokeStyle = '#000';
    ctx.fillStyle = '#000';
    if (o.rect) ctx.fillRect(...o.rect);
    else drawStroke(ctx, o.points, o.size, false);
  } else if (o.type === 'line') {
    ctx.lineCap = 'round';
    ctx.beginPath();
    ctx.moveTo(o.x1, o.y1);
    ctx.lineTo(o.x2, o.y2);
    ctx.stroke();
  } else if (o.type === 'arrow') {
    const angle = Math.atan2(o.y2 - o.y1, o.x2 - o.x1);
    const length = Math.hypot(o.x2 - o.x1, o.y2 - o.y1);
    const head = Math.min(Math.max(12, o.size * 3.5), length);
    ctx.lineCap = 'round';
    ctx.beginPath();
    ctx.moveTo(o.x1, o.y1);
    ctx.lineTo(o.x2 - Math.cos(angle) * head * 0.8, o.y2 - Math.sin(angle) * head * 0.8);
    ctx.stroke();
    ctx.beginPath();
    ctx.moveTo(o.x2, o.y2);
    for (const side of [-1, 1]) {
      ctx.lineTo(o.x2 - Math.cos(angle + side * 0.45) * head, o.y2 - Math.sin(angle + side * 0.45) * head);
    }
    ctx.closePath();
    ctx.fill();
  } else if (o.type === 'box' || o.type === 'ellipse') {
    ctx.lineJoin = 'round';
    ctx.beginPath();
    if (o.type === 'box') ctx.rect(Math.min(o.x1, o.x2), Math.min(o.y1, o.y2), Math.abs(o.x2 - o.x1), Math.abs(o.y2 - o.y1));
    else ctx.ellipse((o.x1 + o.x2) / 2, (o.y1 + o.y2) / 2, Math.abs(o.x2 - o.x1) / 2, Math.abs(o.y2 - o.y1) / 2, 0, 0, Math.PI * 2);
    if (o.fill) {
      ctx.fillStyle = o.fill;
      ctx.fill();
    }
    if (o.outline !== false) ctx.stroke();
  } else if (o.type === 'text') {
    ctx.font = textFont(o.size);
    ctx.textBaseline = 'top';
    String(o.text).split('\n').forEach((line, i) => {
      ctx.fillText(line, o.x, o.y + i * o.size * LINE + o.size * (LINE - 1) / 2);
    });
  } else if (o.type === 'pin') {
    const tip = tipOf(o);
    // First, so the number stays on top.
    if (o.shape) drawPinShape(ctx, o);
    else if (tip) drawPinArrow(ctx, o, tip);
    ctx.fillStyle = o.color || '#000';
    ctx.beginPath();
    ctx.arc(o.x, o.y, o.size / 2, 0, Math.PI * 2);
    ctx.fill();
    ctx.lineWidth = pinEdge(o);
    ctx.strokeStyle = pinContrast(o);
    ctx.stroke();
    ctx.fillStyle = ctx.strokeStyle;
    ctx.font = `700 ${o.size * 0.55}px ${FONT}`;
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    ctx.fillText(String(o.number), o.x, o.y + o.size * 0.03);
  } else if (o.type === 'image') {
    const entry = images.get(o.image);
    if (o.canvas) ctx.drawImage(o.canvas, o.x, o.y);
    else if (entry && entry.loaded) ctx.drawImage(entry.img, o.x, o.y, o.width, o.height);
  }
  ctx.restore();
}

// ---------------------------------------------------------------- layer cache and rendering

const layerCache = new Map();

// The layer's composed canvas, redrawn only when its content changed.
function composeLayer(p, l, hiddenId) {
  const key = p.id + '/' + l.id;
  let cache = layerCache.get(key);
  if (!cache || cache.canvas.width !== p.width || cache.canvas.height !== p.height) {
    cache = { canvas: makeCanvas(p.width, p.height), refs: null };
    layerCache.set(key, cache);
  }
  const objects = hiddenId ? l.objects.filter((o) => o.id !== hiddenId) : l.objects;
  const same = cache.refs && cache.image === l.image && cache.generation === imageGeneration
    && cache.refs.length <= objects.length && cache.refs.every((o, i) => o === objects[i]);
  const ctx = cache.canvas.getContext('2d');
  let start = same ? cache.refs.length : 0;
  if (!same) {
    ctx.clearRect(0, 0, p.width, p.height);
    const base = l.image && images.get(l.image);
    if (base && base.loaded) ctx.drawImage(base.img, 0, 0);
  }
  for (; start < objects.length; start += 1) drawObject(ctx, objects[start]);
  cache.refs = objects.slice();
  cache.image = l.image;
  cache.generation = imageGeneration;
  return cache.canvas;
}

let scratch = null;

// Draws a whole page in page pixels: used for the screen, copying, exporting, sending and picking.
function drawPage(ctx, p, live, hiddenId) {
  ctx.fillStyle = '#ffffff';
  ctx.fillRect(0, 0, p.width, p.height);
  for (const l of p.layers) {
    if (!l.visible) continue;
    let canvas = composeLayer(p, l, hiddenId);
    if (live && live.layerId === l.id) {
      // The stroke in progress is drawn over a copy, so an eraser only touches this layer.
      if (!scratch || scratch.width !== p.width || scratch.height !== p.height) scratch = makeCanvas(p.width, p.height);
      const sctx = scratch.getContext('2d');
      sctx.clearRect(0, 0, p.width, p.height);
      sctx.drawImage(canvas, 0, 0);
      for (const object of live.objects) drawObject(sctx, object);
      canvas = scratch;
    }
    ctx.globalAlpha = l.opacity;
    ctx.drawImage(canvas, 0, 0);
    ctx.globalAlpha = 1;
  }
}

function flatten(p, area) {
  const rect = area || { x: 0, y: 0, w: p.width, h: p.height };
  const canvas = makeCanvas(rect.w, rect.h);
  const ctx = canvas.getContext('2d');
  ctx.translate(-rect.x, -rect.y);
  drawPage(ctx, p);
  return canvas;
}

// flatten() for a picture that is used once: the full-size canvases it had to make for a page
// that is not on the canvas are let go again.
function flattenOnce(p) {
  const kept = new Set(layerCache.keys());
  const canvas = flatten(p);
  if (p.id !== ui.pageId) for (const key of [...layerCache.keys()]) if (!kept.has(key)) layerCache.delete(key);
  return canvas;
}

// ---------------------------------------------------------------- what a page holds for review

// The picture the page started from, sent as its original.
const baseLayer = (p) => p.layers.find((l) => l.image && l.name === 'Screenshot') || p.layers.find((l) => l.image && l.locked);

// The base picture itself does not count, but strokes on its layer do.
function isMarked(p) {
  const base = baseLayer(p);
  return p.layers.some((l) => l.visible && Boolean(l.objects.length || (l !== base && l.image)));
}

// At least a quarter of the number's circle is on the page and has not been erased since.
function pinShows(p, later, o) {
  const x = Math.floor(o.x - o.size / 2) - 1;
  const y = Math.floor(o.y - o.size / 2) - 1;
  const side = Math.ceil(o.size) + 3;
  const ctx = makeCanvas(side, side).getContext('2d');
  ctx.translate(-x, -y);
  const painted = () => ctx.getImageData(0, 0, side, side).data.reduce((n, v, i) => n + (i % 4 === 3 && v > 127 ? 1 : 0), 0);
  drawObject(ctx, { ...o, x2: undefined, shape: undefined });
  const whole = painted();
  for (const eraser of later) if (eraser.type === 'erase') drawObject(ctx, eraser);
  ctx.globalCompositeOperation = 'destination-in';
  ctx.fillRect(0, 0, p.width, p.height);
  return painted() * 4 >= whole;
}

// The pins of a page as a send lists them in text.
function pinsOf(p) {
  const pins = [];
  for (const l of p.layers) {
    if (!l.visible) continue;
    l.objects.forEach((o, i) => {
      if (o.type !== 'pin' || !pinShows(p, l.objects.slice(i + 1), o)) return;
      const tip = tipOf(o);
      const r = o.shape && shapeRect(o);
      const end = r ? { shape: o.shape, around: [r.x, r.y, r.x + r.w, r.y + r.h].map(Math.round) }
        : tip && { x2: Math.round(tip.x), y2: Math.round(tip.y) };
      pins.push({ number: o.number, x: Math.round(o.x), y: Math.round(o.y), ...end, ...(o.text && { text: o.text }) });
    });
  }
  return pins.sort((a, b) => a.number - b.number);
}

// A large screenshot is made smaller before the AI sees it (longest side over 1568 pixels, or over
// 1568 patches of 28 x 28), so small text near a number is sent again at full size.
const shrunk = (p) => Math.max(p.width, p.height) > 1568 || Math.ceil(p.width / 28) * Math.ceil(p.height / 28) > 1568;
const CLOSEUP = { w: 560, h: 420, margin: 40, most: 12, shapeW: 1120, shapeH: 840 };

// Where the close-ups of a page go, for the pins as pinsOf() lists them: [{rect, numbers}], and
// the numbers that get none.
function planCloseups(p, pins) {
  const shots = [];
  const none = [];
  if (!shrunk(p)) return { shots, none };
  const place = (cx, cy, width, height) => {
    const w = Math.min(width, p.width);
    const h = Math.min(height, p.height);
    return { x: clamp(Math.round(cx - w / 2), 0, p.width - w), y: clamp(Math.round(cy - h / 2), 0, p.height - h), w, h };
  };
  const area = (r) => r.w * r.h;
  for (const pin of pins) {
    let rect;
    if (pin.around) {
      const [left, top, right, bottom] = pin.around;
      if (right - left > CLOSEUP.shapeW || bottom - top > CLOSEUP.shapeH) {
        none.push(pin.number); // it gains little
        continue;
      }
      rect = place((left + right) / 2, (top + bottom) / 2,
        Math.max(CLOSEUP.w, right - left + 2 * CLOSEUP.margin), Math.max(CLOSEUP.h, bottom - top + 2 * CLOSEUP.margin));
    } else rect = place(pin.x2 ?? pin.x, pin.y2 ?? pin.y, CLOSEUP.w, CLOSEUP.h);
    // Two that overlap for the most part become one, if that stays small enough to gain anything.
    let shared = null;
    for (const shot of shots) {
      const other = shot.rect;
      const across = Math.min(rect.x + rect.w, other.x + other.w) - Math.max(rect.x, other.x);
      const down = Math.min(rect.y + rect.h, other.y + other.h) - Math.max(rect.y, other.y);
      if (across <= 0 || down <= 0 || across * down <= Math.min(area(rect), area(other)) / 2) continue;
      const x = Math.min(rect.x, other.x);
      const y = Math.min(rect.y, other.y);
      const both = { x, y, w: Math.max(rect.x + rect.w, other.x + other.w) - x, h: Math.max(rect.y + rect.h, other.y + other.h) - y };
      if (both.w > CLOSEUP.shapeW + 2 * CLOSEUP.margin || both.h > CLOSEUP.shapeH + 2 * CLOSEUP.margin) continue;
      shot.rect = both;
      shared = shot;
      break;
    }
    if (shared) shared.numbers.push(pin.number);
    else if (shots.length < CLOSEUP.most) shots.push({ rect, numbers: [pin.number] });
    else none.push(pin.number);
  }
  return { shots, none };
}

// The picture a page started from, which holds nothing its layer does not show on the page: where
// something was erased or moved away, or the canvas is smaller, it is made from the layer as it
// looks. Null if that layer is not shown.
async function originalOf(sketchId, p, base) {
  if (!base || !base.visible || !base.opacity) return null;
  const { img, remote } = images.get(base.image);
  const { w, h } = pictureSize(img);
  if (w <= p.width && h <= p.height && !base.objects.some((o) => o.type === 'erase')) return remote[sketchId];
  const own = makeCanvas(p.width, p.height);
  const layerCtx = own.getContext('2d');
  layerCtx.drawImage(img, 0, 0);
  for (const o of base.objects) if (o.type !== 'pin') drawObject(layerCtx, o);
  const canvas = makeCanvas(p.width, p.height);
  const ctx = canvas.getContext('2d');
  ctx.fillStyle = '#ffffff';
  ctx.fillRect(0, 0, p.width, p.height);
  ctx.drawImage(own, 0, 0);
  return uploadBlob(sketchId, await canvasBlob(canvas));
}

// The drawn page without its numbers, so that a close-up never shows more than the drawn picture
// does. Null if it has no picture.
function cleanPage(p) {
  const canvas = makeCanvas(p.width, p.height);
  const ctx = canvas.getContext('2d');
  ctx.fillStyle = '#ffffff';
  ctx.fillRect(0, 0, p.width, p.height);
  const own = makeCanvas(p.width, p.height);
  const layerCtx = own.getContext('2d');
  let any = false;
  for (const l of p.layers) {
    if (!l.visible) continue;
    any = any || Boolean(l.image) || l.objects.some((o) => o.type === 'image');
    layerCtx.clearRect(0, 0, p.width, p.height);
    if (l.image && images.get(l.image).loaded) layerCtx.drawImage(images.get(l.image).img, 0, 0);
    for (const o of l.objects) if (o.type !== 'pin') drawObject(layerCtx, o);
    ctx.globalAlpha = l.opacity;
    ctx.drawImage(own, 0, 0);
    ctx.globalAlpha = 1;
  }
  return any ? canvas : null;
}

// Makes and uploads the close-ups of a page, at real size: what the send says about them.
async function makeCloseups(sketchId, p, pins) {
  const { shots, none } = planCloseups(p, pins);
  const clean = shots.length ? cleanPage(p) : null;
  if (!clean) return { closeups: [], no_closeup: none.length ? none : [] };
  const closeups = [];
  for (const { rect, numbers } of shots) {
    const image = await uploadBlob(sketchId, await canvasBlob(cropCanvas(clean, rect)));
    closeups.push({ image, numbers, around: [rect.x, rect.y, rect.x + rect.w, rect.y + rect.h] });
  }
  return { closeups, no_closeup: none };
}

// A saved picture is named by its content, so it keeps that name through saving and reloading.
const pictureName = (key) => (key && images.has(key) && Object.values(images.get(key).remote)[0]) || key || null;

function hash(text) {
  let a = 0x811c9dc5;
  let b = 0x01000193;
  for (let i = 0; i < text.length; i += 1) {
    a = Math.imul(a ^ text.charCodeAt(i), 0x01000193);
    b = Math.imul(b ^ text.charCodeAt(i), 0x5bd1e995);
  }
  return (a >>> 0).toString(16).padStart(8, '0') + (b >>> 0).toString(16).padStart(8, '0');
}

const objectPrints = new WeakMap(); // objects are never changed in place

function objectPrint(o) {
  // Not kept for a picture: its name changes when it is first saved.
  if (o.type === 'image') return hash(stable({ ...o, id: undefined, image: pictureName(o.image) }));
  if (!objectPrints.has(o)) objectPrints.set(o, hash(stable({ ...o, id: undefined })));
  return objectPrints.get(o);
}

// Of what a send of the page shows: no IDs and no names.
function fingerprint(p) {
  const base = baseLayer(p);
  return hash(JSON.stringify([p.width, p.height, p.note || '', base ? pictureName(base.image) : null,
    p.layers.filter((l) => l.visible && (l.image || l.objects.length))
      .map((l) => [l.opacity, pictureName(l.image), l.objects.map(objectPrint)])]));
}

const unchangedSinceSent = (p) => Boolean(p.sent) && p.sent.print === fingerprint(p);

// Whether Send ticked includes the page. A tick set by hand wins.
function isTicked(p) {
  if (typeof p.tick === 'boolean') return p.tick;
  return Boolean(isMarked(p) || (p.note || '').trim()) && !unchangedSinceSent(p);
}

let renderQueued = false;

function requestRender() {
  if (renderQueued) return;
  renderQueued = true;
  requestAnimationFrame(render);
}

function render() {
  renderQueued = false;
  const dpr = window.devicePixelRatio || 1;
  const box = view.getBoundingClientRect();
  const width = Math.round(box.width * dpr);
  const height = Math.round(box.height * dpr);
  if (view.width !== width || view.height !== height) {
    view.width = width;
    view.height = height;
    if (ui.fitted) fit();
    placeEditor();
  }
  vctx.setTransform(1, 0, 0, 1, 0, 0);
  vctx.clearRect(0, 0, view.width, view.height);
  const p = page();
  $('empty').hidden = Boolean(p);
  refreshStatus();
  if (!p) return;
  // Device pixels for each CSS pixel, as the bitmap was rounded, so the pointer lines up.
  const sx = view.width / box.width;
  const sy = view.height / box.height;
  vctx.setTransform(sx * ui.zoom, 0, 0, sy * ui.zoom, sx * ui.panX, sy * ui.panY);
  vctx.save();
  vctx.beginPath();
  vctx.rect(0, 0, p.width, p.height);
  vctx.clip();
  const wait = shaping();
  const live = drag && drag.live ? drag.live
    : wait ? { layerId: wait.layerId, objects: [shapePreview(wait, ui.at && toPage(ui.at))] } : null;
  drawPage(vctx, p, live, textEdit ? textEdit.id : wait && wait.object.id);
  if (drag && drag.kind === 'hide' && drag.rect) {
    vctx.fillStyle = HIDE_COLOR;
    vctx.globalAlpha = 0.75;
    vctx.fillRect(drag.rect.x, drag.rect.y, drag.rect.w, drag.rect.h);
    vctx.globalAlpha = 1;
    vctx.strokeStyle = '#fff';
    vctx.lineWidth = px(1) / ui.zoom;
    vctx.strokeRect(drag.rect.x, drag.rect.y, drag.rect.w, drag.rect.h);
  }
  vctx.restore();

  const line = px(1) / ui.zoom; // one interface pixel, in page pixels
  const found = selected();
  if (found && !textEdit) {
    const b = bounds(found.object);
    vctx.lineWidth = line;
    vctx.strokeStyle = '#6ea8fe';
    const pointing = found.object.type === 'pin' && tipOf(found.object);
    if (!pointing && !['arrow', 'line'].includes(found.object.type)) vctx.strokeRect(b.x, b.y, b.w, b.h);
    if (found.object.shape) {
      const r = shapeRect(found.object);
      vctx.setLineDash([5 * line, 5 * line]);
      vctx.strokeRect(r.x, r.y, r.w, r.h);
      vctx.setLineDash([]);
    }
    vctx.fillStyle = '#fff';
    for (const h of handles(found.object)) {
      vctx.fillRect(h.x - 4 * line, h.y - 4 * line, 8 * line, 8 * line);
      vctx.strokeRect(h.x - 4 * line, h.y - 4 * line, 8 * line, 8 * line);
    }
  }
  const marked = !found && ui.selection && findPin(ui.selection.id); // a number on a locked layer
  if (marked && marked.layer.visible) {
    const b = bounds(marked.object);
    vctx.lineWidth = line;
    vctx.strokeStyle = '#6ea8fe';
    vctx.strokeRect(b.x, b.y, b.w, b.h);
  }
  if (ui.area) {
    const a = ui.area;
    vctx.lineWidth = line;
    vctx.strokeStyle = '#000';
    vctx.strokeRect(a.x, a.y, a.w, a.h);
    vctx.strokeStyle = '#fff';
    vctx.setLineDash([5 * line, 5 * line]);
    vctx.strokeRect(a.x, a.y, a.w, a.h);
    vctx.setLineDash([]);
  }
  if (ui.hover && !ui.space && ['pen', 'highlight', 'erase'].includes(ui.tool)) {
    vctx.lineWidth = line;
    vctx.strokeStyle = '#888';
    vctx.beginPath();
    vctx.arc(ui.hover.x, ui.hover.y, toolSize(ui.tool) * pageScale(p) / 2, 0, Math.PI * 2);
    vctx.stroke();
  }
}

// ---------------------------------------------------------------- view

function fit() {
  const p = page();
  if (!p) return;
  const w = stage.clientWidth;
  const h = stage.clientHeight;
  ui.zoom = clamp(Math.min((w - px(32)) / p.width, (h - px(32)) / p.height), 0.05, 8);
  ui.panX = (w - p.width * ui.zoom) / 2;
  ui.panY = (h - p.height * ui.zoom) / 2;
  ui.fitted = true;
}

function zoomTo(zoom, cx = stage.clientWidth / 2, cy = stage.clientHeight / 2) {
  const next = clamp(zoom, ZOOM_MIN, ZOOM_MAX);
  ui.panX = cx - (cx - ui.panX) * (next / ui.zoom);
  ui.panY = cy - (cy - ui.panY) * (next / ui.zoom);
  ui.zoom = next;
  ui.fitted = false;
  placeEditor();
  requestRender();
}

const ZOOM_MIN = 0.05;
const ZOOM_MAX = 16;

function refreshStatus() {
  const p = page();
  const found = selected();
  const box = ui.area || (found && bounds(found.object));
  $('status-pointer').textContent = p && ui.pointer ? `${Math.floor(ui.pointer.x)}, ${Math.floor(ui.pointer.y)}` : '';
  $('status-selection').textContent = box ? `Selection ${Math.round(box.w)} x ${Math.round(box.h)}` : '';
  $('status-page').textContent = p ? `Page ${p.width} x ${p.height}` : '';
  const hint = p && ui.tool === 'pin' ? 'Shift-click: a box. Ctrl-click: a circle.' : '';
  if ($('status-hint').textContent !== hint) $('status-hint').textContent = $('status-hint').title = hint;
  const waiting = shaping();
  const next = !waiting ? '' : waiting.anchor ? 'Move to size it, then click'
    : waiting.kind === 'box' ? "Click the box's first corner" : "Click the circle's center";
  const ask = next && `${next}. Esc leaves a plain number.`;
  $('shape-hint').hidden = !ask;
  if ($('shape-hint').textContent !== ask) $('shape-hint').textContent = ask;
  // The slider is logarithmic.
  $('zoom').value = Math.round(100 * Math.log(ui.zoom / ZOOM_MIN) / Math.log(ZOOM_MAX / ZOOM_MIN));
  $('zoom-value').textContent = `${Math.round(ui.zoom * 100)}%`;
}

$('zoom').addEventListener('input', () => zoomTo(ZOOM_MIN * (ZOOM_MAX / ZOOM_MIN) ** (Number($('zoom').value) / 100)));

function toPage(event) {
  const rect = view.getBoundingClientRect();
  return { x: (event.clientX - rect.left - ui.panX) / ui.zoom, y: (event.clientY - rect.top - ui.panY) / ui.zoom };
}

// ---------------------------------------------------------------- history

const undoStack = [];
const redoStack = [];
let coalesce = { key: null, time: 0 };

const copyPages = (pages) => pages.map((p) => ({ ...p, layers: p.layers.map((l) => ({ ...l, objects: l.objects.slice() })) }));
const snapshot = () => ({ pages: copyPages(doc.pages), pageId: ui.pageId, layerId: ui.layerId });

function pushHistory(state) {
  undoStack.push(state);
  if (undoStack.length > HISTORY_LIMIT) undoStack.shift();
  redoStack.length = 0;
  coalesce.key = null;
}

// A page's note, tick and sent mark are not part of undo: a restored page keeps the ones it
// has now.
function keepReview(restored, current) {
  for (const p of restored) {
    const now = current.find((x) => x.id === p.id);
    if (!now) continue;
    for (const key of ['note', 'tick', 'sent']) {
      if (now[key] === undefined) delete p[key];
      else p[key] = now[key];
    }
  }
}

// Every document change goes through here, or through pushHistory for drags. Changes with
// the same key in quick succession (a slider, the color picker) are one undo step.
function change(fn, key) {
  const now = Date.now();
  if (!key || coalesce.key !== key || now - coalesce.time > 1000) pushHistory(snapshot());
  coalesce = { key: key || null, time: now };
  fn();
  changed();
}

function changed() {
  markDirty();
  refresh();
}

function step(from, to) {
  finishText();
  if (drag || !from.length) return;
  shapeWait = null;
  const back = snapshot();
  const state = from.pop();
  const held = imageKeys(doc.pages);
  // Stepping back again shows the page that changes, unless this step adds or removes a page.
  if (state.pages.length === doc.pages.length && state.pageId !== ui.pageId) {
    back.pageId = state.pageId;
    back.layerId = state.layerId;
  }
  to.push(back);
  keepReview(state.pages, doc.pages);
  doc.pages = state.pages;
  const shown = page();
  const size = shown && `${shown.width} ${shown.height}`;
  const left = ui.pageId;
  saveView();
  ui.pageId = state.pageId;
  ui.layerId = state.layerId;
  coalesce.key = null;
  fixCurrent();
  const now = page();
  if (ui.pageId !== left) {
    // The area and selection belong to the page left behind.
    ui.area = null;
    ui.selection = null;
    restoreView(state.layerId);
  } else if (size !== (now && `${now.width} ${now.height}`)) {
    ui.area = null;
    fit();
  }
  changed();
  if (from === redoStack) hiddenAgain(held);
}

const undo = () => step(undoStack, redoStack);
const redo = () => step(redoStack, undoStack);

// Keeps the current page and layer pointing at something that exists.
function fixCurrent() {
  if (!page()) ui.pageId = doc.pages.length ? doc.pages[0].id : null;
  const p = page();
  if (p && !layer()) ui.layerId = p.layers.length ? p.layers[p.layers.length - 1].id : null;
}

// ---------------------------------------------------------------- objects: find, measure, edit

function selected() {
  const p = page();
  if (!p || !ui.selection) return null;
  const l = p.layers.find((x) => x.id === ui.selection.layerId);
  const object = l && l.visible && !l.locked && l.objects.find((o) => o.id === ui.selection.id);
  return object ? { layer: l, object } : null;
}

const pinBox = (o) => ({ x: o.x - o.size / 2, y: o.y - o.size / 2, w: o.size, h: o.size }); // the number alone

function bounds(o) {
  if (o.rect) return { x: o.rect[0], y: o.rect[1], w: o.rect[2], h: o.rect[3] };
  if (o.points) {
    const xs = o.points.map((p) => p[0]);
    const ys = o.points.map((p) => p[1]);
    const pad = o.size;
    const x = xs.reduce((a, b) => Math.min(a, b)) - pad;
    const y = ys.reduce((a, b) => Math.min(a, b)) - pad;
    return { x, y, w: xs.reduce((a, b) => Math.max(a, b)) + pad - x, h: ys.reduce((a, b) => Math.max(a, b)) + pad - y };
  }
  if (o.type === 'text') return { x: o.x, y: o.y, ...textSize(o) };
  if (o.type === 'pin') {
    const box = pinBox(o);
    const tip = tipOf(o);
    if (!tip) return box;
    const pad = o.shape ? (shapeLine(o) + pinEdge(o)) / 2 : o.size / 4;
    const far = o.shape ? shapeRect(o) : { x: tip.x, y: tip.y, w: 0, h: 0 };
    const x = Math.min(box.x, far.x - pad);
    const y = Math.min(box.y, far.y - pad);
    return { x, y, w: Math.max(box.x + box.w, far.x + far.w + pad) - x, h: Math.max(box.y + box.h, far.y + far.h + pad) - y };
  }
  if (o.type === 'image') return { x: o.x, y: o.y, w: o.width, h: o.height };
  return { x: Math.min(o.x1, o.x2), y: Math.min(o.y1, o.y2), w: Math.abs(o.x2 - o.x1), h: Math.abs(o.y2 - o.y1) };
}

const inside = (b, p, pad = 0) => p.x >= b.x - pad && p.x <= b.x + b.w + pad && p.y >= b.y - pad && p.y <= b.y + b.h + pad;

function segmentDistance(p, ax, ay, bx, by) {
  const dx = bx - ax;
  const dy = by - ay;
  const t = clamp(((p.x - ax) * dx + (p.y - ay) * dy) / (dx * dx + dy * dy || 1), 0, 1);
  return Math.hypot(p.x - ax - t * dx, p.y - ay - t * dy);
}

function hits(o, p) {
  const reach = px(6) / ui.zoom + (o.size || 0) / 2;
  if (o.type === 'pen') {
    return o.points.some((a, i) => {
      const b = o.points[i + 1] || a;
      return segmentDistance(p, a[0], a[1], b[0], b[1]) <= reach + o.size / 4;
    });
  }
  if (o.type === 'highlight') {
    return o.points.some((a, i) => {
      const b = o.points[i + 1] || a;
      return segmentDistance(p, a[0], a[1], b[0], b[1]) <= reach;
    });
  }
  if (o.type === 'pin') {
    const tip = tipOf(o);
    if (inside(pinBox(o), p)) return true;
    if (!o.shape) return Boolean(tip && segmentDistance(p, o.x, o.y, tip.x, tip.y) <= px(6) / ui.zoom + o.size / 4);
    // The dotted line and the shape's outline, not the empty middle of the shape.
    const near = shapeNear(o);
    return Boolean(near && segmentDistance(p, o.x, o.y, near.x, near.y) <= px(6) / ui.zoom + o.size / 4)
      || hits({ type: o.shape, size: shapeLine(o), x1: o.x2 - o.w / 2, y1: o.y2 - o.h / 2, x2: o.x2 + o.w / 2, y2: o.y2 + o.h / 2 }, p);
  }
  if (o.type === 'arrow') return segmentDistance(p, o.x1, o.y1, o.x2, o.y2) <= reach + o.size;
  if (o.type === 'line') return segmentDistance(p, o.x1, o.y1, o.x2, o.y2) <= reach;
  if (o.fill && o.type === 'box') return inside(bounds(o), p, reach);
  if (o.fill && o.type === 'ellipse') {
    const b = bounds(o);
    return Math.hypot((p.x - b.x - b.w / 2) / (b.w / 2 + reach), (p.y - b.y - b.h / 2) / (b.h / 2 + reach)) <= 1;
  }
  if (o.type === 'image') return inside(bounds(o), p) && opaqueAt(o, p);
  if (o.type === 'box') {
    const b = bounds(o);
    return inside(b, p, reach) && !(p.x > b.x + reach && p.x < b.x + b.w - reach && p.y > b.y + reach && p.y < b.y + b.h - reach);
  }
  if (o.type === 'ellipse') {
    const b = bounds(o);
    const rx = b.w / 2 || 1;
    const ry = b.h / 2 || 1;
    const d = Math.hypot((p.x - b.x - rx) / rx, (p.y - b.y - ry) / ry);
    return Math.abs(d - 1) * Math.min(rx, ry) <= reach;
  }
  return o.type !== 'erase' && inside(bounds(o), p);
}

// A filled area is mostly see-through, so only its painted pixels can be clicked.
function opaqueAt(o, point) {
  const entry = images.get(o.image);
  if (!entry || !entry.loaded) return true;
  const ctx = makeCanvas(1, 1).getContext('2d');
  ctx.translate(-point.x, -point.y);
  ctx.drawImage(entry.img, o.x, o.y, o.width, o.height);
  return ctx.getImageData(0, 0, 1, 1).data[3] > 0;
}

// Whether anything of the layer is still painted near the point, so erased parts are not picked up.
function paintedNear(p, l, point) {
  const r = Math.ceil(px(6) / ui.zoom);
  const data = composeLayer(p, l).getContext('2d').getImageData(Math.round(point.x) - r, Math.round(point.y) - r, r * 2 + 1, r * 2 + 1).data;
  for (let i = 3; i < data.length; i += 4) if (data[i]) return true;
  return false;
}

function objectAt(point, type) {
  const p = page();
  for (let i = p.layers.length - 1; i >= 0; i -= 1) {
    const l = p.layers[i];
    if (!l.visible || l.locked) continue;
    const erased = l.objects.some((o) => o.type === 'erase');
    for (let j = l.objects.length - 1; j >= 0; j -= 1) {
      const o = l.objects[j];
      if ((!type || o.type === type) && hits(o, point) && (!erased || paintedNear(p, l, point))) return { layer: l, object: o };
    }
  }
  return null;
}

function moved(o, dx, dy) {
  if (o.rect) return { ...o, rect: [o.rect[0] + dx, o.rect[1] + dy, o.rect[2], o.rect[3]] };
  if (o.points) return { ...o, points: o.points.map((p) => [round(p[0] + dx), round(p[1] + dy), p[2]]) };
  if ('x1' in o) return { ...o, x1: round(o.x1 + dx), y1: round(o.y1 + dy), x2: round(o.x2 + dx), y2: round(o.y2 + dy) };
  const next = { ...o, x: round(o.x + dx), y: round(o.y + dy) };
  if (o.x2 !== undefined) Object.assign(next, { x2: round(o.x2 + dx), y2: round(o.y2 + dy) }); // a pin's tip
  return next;
}

function handles(o) {
  if (o.type === 'arrow' || o.type === 'line') return [{ name: '1', x: o.x1, y: o.y1 }, { name: '2', x: o.x2, y: o.y2 }];
  if (o.type === 'pin') {
    // Outside the middle of the number, which stays free for moving the whole pin.
    const away = Math.max(o.size / 2, px(14) / ui.zoom);
    const tip = tipOf(o);
    if (!tip) return [{ name: 'tip', x: o.x + away, y: o.y + away }]; // pulled out into an arrow
    const angle = Math.atan2(tip.y - o.y, tip.x - o.x);
    const ends = [{ name: 'tip', ...tip }, { name: 'number', x: o.x - Math.cos(angle) * away, y: o.y - Math.sin(angle) * away }];
    // A shape moves by the handle in its middle and is resized by its corners.
    return o.shape ? [...ends, ...corners(shapeRect(o))] : ends;
  }
  if (!['box', 'ellipse', 'text', 'image'].includes(o.type)) return [];
  return corners(bounds(o));
}

function corners(b) {
  return [
    { name: 'nw', x: b.x, y: b.y }, { name: 'ne', x: b.x + b.w, y: b.y },
    { name: 'sw', x: b.x, y: b.y + b.h }, { name: 'se', x: b.x + b.w, y: b.y + b.h },
  ];
}

// The handle under the point: the nearest, as those of a small shape lie close together.
function handleAt(o, point) {
  const away = (h) => Math.hypot(h.x - point.x, h.y - point.y);
  const near = handles(o).reduce((a, h) => (!a || away(h) < away(a) ? h : a), null);
  return near && away(near) <= px(9) / ui.zoom ? near : null;
}

function snapped(from, to, type) {
  const dx = to.x - from.x;
  const dy = to.y - from.y;
  if (type === 'arrow' || type === 'line') {
    const angle = Math.round(Math.atan2(dy, dx) / (Math.PI / 4)) * (Math.PI / 4);
    const length = Math.hypot(dx, dy);
    return { x: from.x + Math.cos(angle) * length, y: from.y + Math.sin(angle) * length };
  }
  const side = Math.max(Math.abs(dx), Math.abs(dy));
  return { x: from.x + side * (Math.sign(dx) || 1), y: from.y + side * (Math.sign(dy) || 1) };
}

function resized(o, handle, point, shift) {
  if (o.type === 'pin' && o.shape && handle.length === 2) { // a corner of its shape
    const r = shapeRect(o);
    const anchor = { x: handle.includes('w') ? r.x + r.w : r.x, y: handle.includes('n') ? r.y + r.h : r.y };
    const to = shift ? snapped(anchor, point, o.shape) : point;
    return {
      ...o, x2: round((anchor.x + to.x) / 2), y2: round((anchor.y + to.y) / 2),
      w: round(Math.max(4, Math.abs(to.x - anchor.x))), h: round(Math.max(4, Math.abs(to.y - anchor.y))),
    };
  }
  if (o.type === 'pin') {
    const other = handle === 'number' ? { x: o.x2, y: o.y2 } : o;
    const to = shift ? snapped(other, point, 'arrow') : point;
    return handle === 'number' ? { ...o, x: round(to.x), y: round(to.y) } : { ...o, x2: round(to.x), y2: round(to.y) };
  }
  if (o.type === 'arrow' || o.type === 'line') {
    const other = handle === '1' ? { x: o.x2, y: o.y2 } : { x: o.x1, y: o.y1 };
    const to = shift ? snapped(other, point, o.type) : point;
    return handle === '1' ? { ...o, x1: round(to.x), y1: round(to.y) } : { ...o, x2: round(to.x), y2: round(to.y) };
  }
  const b = bounds(o);
  const anchor = { x: handle.includes('w') ? b.x + b.w : b.x, y: handle.includes('n') ? b.y + b.h : b.y };
  if (o.type === 'box' || o.type === 'ellipse') {
    const to = shift ? snapped(anchor, point, o.type) : point;
    return { ...o, x1: round(anchor.x), y1: round(anchor.y), x2: round(to.x), y2: round(to.y) };
  }
  // Text and pictures keep their proportions. The pointer is measured along the diagonal, so
  // that a thin one, such as what is left of an erased line, does not leap in size.
  const across = handle.includes('w') ? -b.w : b.w;
  const down = handle.includes('n') ? -b.h : b.h;
  const scale = Math.max(0, (point.x - anchor.x) * across + (point.y - anchor.y) * down) / (b.w * b.w + b.h * b.h || 1);
  const next = o.type === 'text'
    ? { ...o, size: round(clamp(o.size * scale, 8, 1600)) }
    : { ...o, width: round(Math.max(8, o.width * scale)), height: round(Math.max(8, o.height * scale)) };
  const size = o.type === 'text' ? textSize(next) : { w: next.width, h: next.height };
  next.x = round(handle.includes('w') ? anchor.x - size.w : anchor.x);
  next.y = round(handle.includes('n') ? anchor.y - size.h : anchor.y);
  return next;
}

function replaceObject(l, object) {
  l.objects = l.objects.map((o) => (o.id === object.id ? object : o));
}

// A moved object goes above any later eraser stroke it now sits under, so it is not cut by it.
function liftAboveErasers(l, id) {
  const index = l.objects.findIndex((o) => o.id === id);
  const object = l.objects[index];
  if (!object) return;
  const a = bounds(object);
  const cut = l.objects.slice(index + 1).some((o) => {
    if (o.type !== 'erase') return false;
    const b = bounds(o);
    return a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h;
  });
  if (cut) l.objects = [...l.objects.filter((o) => o.id !== id), object];
}

// Eraser strokes stay where they are, so an object they have cut is turned into a picture of
// what is left before it moves. Returns the object itself when nothing of it was erased.
// A number with text is never turned into a picture, or its text would be lost.
function baked(l, object) {
  if (object.type === 'pin' && object.text) return object;
  const erasers = l.objects.slice(l.objects.findIndex((o) => o.id === object.id) + 1).filter((o) => o.type === 'erase');
  if (!erasers.length || (object.type === 'image' && !images.get(object.image).loaded)) return object;
  const b = bounds(object);
  const pad = object.type === 'image' ? 0 : Math.max(16, object.size * 4); // room for arrow heads and glyphs
  const x = Math.floor(b.x - pad);
  const y = Math.floor(b.y - pad);
  const canvas = makeCanvas(Math.ceil(b.x + b.w + pad) - x, Math.ceil(b.y + b.h + pad) - y);
  const ctx = canvas.getContext('2d');
  ctx.translate(-x, -y);
  const pixels = () => ctx.getImageData(0, 0, canvas.width, canvas.height).data;
  drawObject(ctx, object);
  const whole = pixels();
  for (const eraser of erasers) drawObject(ctx, eraser);
  const left = pixels();
  let cut = false;
  let x1 = canvas.width;
  let y1 = canvas.height;
  let x2 = 0;
  let y2 = 0;
  for (let i = 3; i < left.length; i += 4) {
    if (left[i] !== whole[i]) cut = true;
    if (!left[i]) continue;
    const px = ((i - 3) / 4) % canvas.width;
    const py = Math.floor((i - 3) / 4 / canvas.width);
    x1 = Math.min(x1, px);
    y1 = Math.min(y1, py);
    x2 = Math.max(x2, px + 1);
    y2 = Math.max(y2, py + 1);
  }
  if (!cut) return object;
  const rect = x2 ? { x: x1, y: y1, w: x2 - x1, h: y2 - y1 } : { x: 0, y: 0, w: 1, h: 1 };
  return { ...imageObject(canvasImage(cropCanvas(canvas, rect)), x + rect.x, y + rect.y, rect.w, rect.h), id: object.id };
}

function deleteSelection() {
  const found = selected();
  if (!found) return;
  change(() => { found.layer.objects = found.layer.objects.filter((o) => o.id !== found.object.id); });
  ui.selection = null;
  refresh();
}

function nudge(dx, dy) {
  const found = selected();
  if (!found) return;
  change(() => {
    replaceObject(found.layer, moved(baked(found.layer, found.object), dx, dy));
    liftAboveErasers(found.layer, found.object.id);
  }, 'nudge' + found.object.id);
}

function drawableLayer() {
  const l = layer();
  if (!l) return null;
  if (l.locked || !l.visible) {
    toast(l.locked ? `"${l.name}" is locked. Pick another layer or unlock it.` : `"${l.name}" is hidden. Show it to draw on it.`);
    return null;
  }
  return l;
}

// ---------------------------------------------------------------- selected area

const areaErase = (a) => ({ id: newId('o'), type: 'erase', size: 0, points: [], rect: [a.x, a.y, a.w, a.h] });
const imageObject = (key, x, y, width, height) => ({ id: newId('o'), type: 'image', image: key, x, y, width, height });

function isBlank(canvas) {
  const data = canvas.getContext('2d').getImageData(0, 0, canvas.width, canvas.height).data;
  for (let i = 3; i < data.length; i += 4) if (data[i]) return false;
  return true;
}

// Ctrl+C and Ctrl+X: the area of the active layer, or the flattened picture when that layer is
// locked, hidden or empty there.
function copyArea() {
  const p = page();
  const a = ui.area;
  const l = layer();
  let canvas = l && l.visible && !l.locked ? cropCanvas(composeLayer(p, l), a) : null;
  if (!canvas || isBlank(canvas)) canvas = flatten(p, a);
  ui.clip = { ...a, canvas };
  copyCanvas(canvas, 'area');
}

function clearArea() {
  const l = drawableLayer();
  if (!l || !ui.area) return false;
  change(() => l.objects.push(areaErase(ui.area)));
  return true;
}

function cutArea() {
  if (!ui.area || !drawableLayer()) return;
  copyArea();
  clearArea();
}

function selectAll() {
  const p = page();
  if (!p) return;
  setTool('area');
  ui.area = { x: 0, y: 0, w: p.width, h: p.height };
  refresh();
}

// ---------------------------------------------------------------- hide

// Hide paints a dark block over the pixels of every picture of the page, for good: each gets a new
// picture without them, so the old one leaves the file at the next save. Pictures are never changed
// in place, as another page may use the same one, and undo needs the old one while the sketch is open.
const HIDE_COLOR = '#1c1d22';
const HIDE_HINT = 'Drag over what must not be sent: it is painted out of every picture of this screenshot. '
  + 'Your own drawing, text and numbers stay. Undo works until the sketch is closed; then it is final.';
const STILL_IN_FILE = ' What you hid is still in the file.';

// The rectangle between two points, whole pixels outward, within the page.
function hideRect(p, from, to) {
  const x1 = clamp(Math.floor(Math.min(from.x, to.x)), 0, p.width);
  const y1 = clamp(Math.floor(Math.min(from.y, to.y)), 0, p.height);
  const x2 = clamp(Math.ceil(Math.max(from.x, to.x)), 0, p.width);
  const y2 = clamp(Math.ceil(Math.max(from.y, to.y)), 0, p.height);
  return x2 > x1 && y2 > y1 ? { x: x1, y: y1, w: x2 - x1, h: y2 - y1 } : null;
}

const pictureSize = (img) => ({ w: img.naturalWidth || img.width, h: img.naturalHeight || img.height });

// A copy of the picture shown at x, y in width by height page pixels, without anything that must
// not stay in it: what lies in the area, what an eraser covers (a moved or cut area too), and what
// is outside the page. `base` is a layer's own picture, which is cut to the page's size.
// Null if it holds none of these; `image` is null if nothing of it is on the page.
function cleanedPicture(p, area, key, erasers, base, x = 0, y = 0, width = 0, height = 0) {
  const { img } = images.get(key);
  const { w, h } = pictureSize(img);
  const shownW = width || w;
  const shownH = height || h;
  if (x >= p.width || y >= p.height || x + shownW <= 0 || y + shownH <= 0) return { image: null, hit: false };
  const sx = w / shownW;
  const sy = h / shownH;
  // A picture drawn smaller, larger or between pixels mixes neighbours: paint a little more.
  const spill = (scale, at) => (scale === 1 && Number.isInteger(at) ? 0 : Math.ceil(scale) + 1);
  const x1 = Math.max(0, Math.floor((area.x - x) * sx) - spill(sx, x));
  const y1 = Math.max(0, Math.floor((area.y - y) * sy) - spill(sy, y));
  const x2 = Math.min(w, Math.ceil((area.x + area.w - x) * sx) + spill(sx, x));
  const y2 = Math.min(h, Math.ceil((area.y + area.h - y) * sy) + spill(sy, y));
  const hit = x2 > x1 && y2 > y1;
  // The part of the picture that is on the page.
  const left = Math.max(0, Math.floor(-x * sx));
  const top = Math.max(0, Math.floor(-y * sy));
  const right = Math.min(w, Math.ceil((p.width - x) * sx));
  const bottom = Math.min(h, Math.ceil((p.height - y) * sy));
  const outside = left > 0 || top > 0 || right < w || bottom < h;
  const cutting = erasers.filter((eraser) => {
    const b = bounds(eraser);
    return b.x < x + shownW && b.x + b.w > x && b.y < y + shownH && b.y + b.h > y;
  });
  if (!hit && !cutting.length && !outside) return null;
  const canvas = makeCanvas(base ? right : w, base ? bottom : h);
  const ctx = canvas.getContext('2d');
  ctx.drawImage(img, 0, 0);
  ctx.setTransform(sx, 0, 0, sy, -x * sx, -y * sy);
  for (const eraser of cutting) drawObject(ctx, eraser);
  ctx.setTransform(1, 0, 0, 1, 0, 0);
  ctx.clearRect(0, 0, w, top);
  ctx.clearRect(0, 0, left, h);
  ctx.clearRect(0, bottom, w, h);
  ctx.clearRect(right, 0, w, h);
  if (hit) {
    ctx.fillStyle = HIDE_COLOR;
    ctx.fillRect(x1, y1, x2 - x1, y2 - y1);
  }
  let url = canvas.toDataURL('image/png');
  // A large photo may be too big as PNG, and JPEG has no see-through parts.
  if (url.length * 0.75 > MAX_IMAGE_BYTES && !cutting.length && !outside) url = canvas.toDataURL('image/jpeg', 0.92);
  if (url.length * 0.75 > MAX_IMAGE_BYTES) throw new Error('The painted picture would be over 32 MB, so nothing was hidden.');
  return { image: canvasImage(canvas, url), hit };
}

// Every layer counts, hidden and locked ones too.
function hideArea(area) {
  if (send.busy) { // also one that began while the rectangle was dragged
    toast('Wait until the send is done, then hide.');
    return;
  }
  const p = page();
  if (!p) return;
  if ([...imageKeys([p])].some((key) => !images.get(key) || !images.get(key).loaded)) {
    toast('A picture of this screenshot is not loaded, so nothing was hidden. Try again in a moment.');
    return;
  }
  const taken = new Set(); // the old pictures
  const made = new Set(); // the new ones
  let hit = false;
  let results;
  try {
    results = p.layers.map((l) => {
      const erasersAfter = (i) => l.objects.slice(i + 1).filter((o) => o.type === 'erase');
      const replaced = (old, found) => {
        taken.add(pictureName(old));
        if (found.image) made.add(found.image);
        hit = hit || found.hit;
        return found.image;
      };
      let { image } = l;
      if (image) {
        const found = cleanedPicture(p, area, image, erasersAfter(-1), true);
        if (found) image = replaced(image, found);
      }
      const objects = l.objects.flatMap((o, i) => {
        if (o.type !== 'image') return [o];
        const found = cleanedPicture(p, area, o.image, erasersAfter(i), false, o.x, o.y, o.width, o.height);
        if (!found) return [o];
        const key = replaced(o.image, found);
        return key ? [{ ...o, image: key }] : [];
      });
      return { image, objects };
    });
  } catch (error) {
    toast(error.message);
    return;
  }
  if (!hit) {
    toast('There is no picture there to hide. Your own drawing is not changed by Hide.');
    return;
  }
  doc.scrub = true; // from now on a save leaves no copy of a picture behind
  doc.hideKeys = new Set([...(doc.hideKeys || []), ...made]);
  change(() => {
    p.layers.forEach((l, i) => {
      l.image = results[i].image;
      l.objects = results[i].objects;
    });
  });
  doc.hidSeq = changeSeq;
  ui.clip = null; // an area copied before may show it
  for (const key of [...layerCache.keys()]) if (key.startsWith(`${p.id}/`)) layerCache.delete(key);
  if (doc.pages.some((other) => other !== p && [...imageKeys([other])].some((key) => taken.has(pictureName(key))))) {
    toast('Another screenshot of this sketch uses the same picture and still shows it. Hide it there too.');
  }
  offerRemoveSent(doc, p.id).catch((error) => toast(error.message));
}

// Sends made before still hold the old picture.
async function offerRemoveSent(sketch, pageId) {
  if (!sketch.id) return;
  const path = `/api/sketches/${sketch.id}/sent/${pageId}`;
  const { sends } = await api(path);
  if (!sends.length || doc !== sketch) return;
  const which = `${sends.length === 1 ? 'send' : 'sends'} ${sends.join(', ')}`;
  const agreed = await confirmed(`This screenshot was sent before from this sketch (${which}), and those copies still show what you just hid. `
    + "Remove that screenshot's pictures from this program's Sent folder? What your AI has already seen cannot be taken back.",
  'Remove them');
  if (!agreed) return;
  await sendJson(`${path}/remove`, 'POST', {});
  toast('Removed from the Sent folder. What your AI has already seen cannot be taken back.');
}

// A Redo that hides again is like hiding: sends made meanwhile are asked about, after a send
// that is still running.
function hiddenAgain(before) {
  const p = page();
  if (!p || !doc.hideKeys || ![...imageKeys([p])].some((key) => doc.hideKeys.has(key) && !before.has(key))) return;
  if (send.busy) doc.offerPage = p.id;
  else offerRemoveSent(doc, p.id).catch((error) => toast(error.message));
}

// ---------------------------------------------------------------- paint bucket

// Fills the area of similar color around the point, judged on the visible page, and adds it
// to the active layer as a picture.
function bucketFill(point, color) {
  const p = page();
  const x = Math.floor(point.x);
  const y = Math.floor(point.y);
  if (x < 0 || y < 0 || x >= p.width || y >= p.height) return;
  const l = drawableLayer();
  if (!l) return;
  const { width, height } = p;
  const data = flatten(p).getContext('2d').getImageData(0, 0, width, height).data;
  const start = (y * width + x) * 4;
  const wanted = [data[start], data[start + 1], data[start + 2]];
  const mask = new Uint8Array(width * height);
  const stack = [y * width + x];
  let left = x;
  let right = x;
  let top = y;
  let bottom = y;
  const matches = (i) => Math.abs(data[i * 4] - wanted[0]) <= ui.tolerance
    && Math.abs(data[i * 4 + 1] - wanted[1]) <= ui.tolerance && Math.abs(data[i * 4 + 2] - wanted[2]) <= ui.tolerance;
  while (stack.length) {
    const i = stack.pop();
    if (mask[i] || !matches(i)) continue;
    mask[i] = 1;
    const px = i % width;
    const py = (i - px) / width;
    left = Math.min(left, px);
    right = Math.max(right, px);
    top = Math.min(top, py);
    bottom = Math.max(bottom, py);
    if (px > 0) stack.push(i - 1);
    if (px < width - 1) stack.push(i + 1);
    if (py > 0) stack.push(i - width);
    if (py < height - 1) stack.push(i + width);
  }
  const w = right - left + 1;
  const h = bottom - top + 1;
  const canvas = makeCanvas(w, h);
  const ctx = canvas.getContext('2d');
  const pixels = ctx.createImageData(w, h);
  const rgb = hexToRgb(color);
  for (let row = 0; row < h; row += 1) {
    for (let column = 0; column < w; column += 1) {
      if (mask[(row + top) * width + column + left]) pixels.data.set([...rgb, 255], (row * w + column) * 4);
    }
  }
  ctx.putImageData(pixels, 0, 0);
  const key = canvasImage(canvas);
  change(() => l.objects.push(imageObject(key, left, top, w, h)));
  remember(color);
}

// ---------------------------------------------------------------- whole-page changes

// A smaller canvas cuts the layers' own pictures too; undo brings them back.
function resizePage(p, width, height) {
  change(() => {
    for (const l of p.layers) {
      const base = l.image && images.get(l.image);
      if (!base || !base.loaded) continue;
      const { w, h } = pictureSize(base.img);
      if (w > width || h > height) l.image = canvasImage(cropCanvas(base.img, { x: 0, y: 0, w: Math.min(w, width), h: Math.min(h, height) }));
    }
    p.width = width;
    p.height = height;
  });
  ui.area = null;
  fit();
  refresh();
}

// Text and shapes stay editable: they move, and only the layer's base picture is cut.
function cropPage(p, a) {
  change(() => {
    for (const l of p.layers) {
      const base = l.image && images.get(l.image);
      if (base && base.loaded) {
        l.image = canvasImage(cropCanvas(base.img, a));
      }
      l.objects = l.objects.map((o) => moved(o, -a.x, -a.y));
    }
    p.width = a.w;
    p.height = a.h;
  });
  ui.area = null;
  ui.selection = null;
  fit();
  refresh();
}

// Rotating and flipping bake each layer into one picture. Pins that no eraser has touched stay
// pins above it, so their numbers stay upright and are still listed.
function transformPage(p, kind) {
  const width = kind === 'rotate' ? p.height : p.width;
  const height = kind === 'rotate' ? p.width : p.height;
  const turn = (x, y) => (kind === 'rotate' ? [width - y, x] : kind === 'flip-h' ? [width - x, y] : [x, height - y]).map(round);
  const turnPin = (o) => {
    const [x, y] = turn(o.x, o.y);
    if (o.x2 === undefined) return { ...o, x, y };
    const [x2, y2] = turn(o.x2, o.y2);
    const sides = o.shape && kind === 'rotate' ? { w: o.h, h: o.w } : {};
    return { ...o, x, y, x2, y2, ...sides };
  };
  const results = p.layers.map((l) => {
    if (!l.image && !l.objects.length) return null;
    const pins = l.objects.filter((o) => o.type === 'pin' && baked(l, o) === o);
    const rest = l.objects.filter((o) => !pins.includes(o));
    const result = { image: null, objects: pins.map(turnPin) };
    if (!l.image && rest.every((o) => o.type === 'erase')) return result;
    const canvas = makeCanvas(width, height);
    const ctx = canvas.getContext('2d');
    if (kind === 'rotate') {
      ctx.translate(width, 0);
      ctx.rotate(Math.PI / 2);
    } else {
      ctx.translate(kind === 'flip-h' ? width : 0, kind === 'flip-v' ? height : 0);
      ctx.scale(kind === 'flip-h' ? -1 : 1, kind === 'flip-v' ? -1 : 1);
    }
    ctx.drawImage(composeLayer(p, { ...l, objects: rest }), 0, 0);
    return { ...result, image: canvasImage(canvas) };
  });
  change(() => {
    p.layers.forEach((l, i) => {
      if (!results[i]) return;
      l.image = results[i].image;
      l.objects = results[i].objects;
    });
    p.width = width;
    p.height = height;
  });
  ui.area = null;
  ui.selection = null;
  fit();
  refresh();
}

async function pageMenu() {
  finishText();
  const p = page();
  if (!p) return;
  const choices = [['Rotate 90\u00b0', 'rotate'], ['Flip horizontally', 'flip-h'], ['Flip vertically', 'flip-v'], ['Resize canvas', 'resize']];
  if (ui.area) choices.push(['Crop to selection', 'crop']);
  const choice = await question(ui.area ? 'Change this page' : 'Change this page. To crop, select an area (M) first.', choices);
  if (!choice || page() !== p) return;
  const area = ui.area;
  if (choice !== 'resize') {
    // These redraw the pictures, so all of them must be there first.
    try {
      await picturesReady([p]);
    } catch {
      return; // addImage has already said so.
    }
    if (page() !== p) return;
  }
  if (choice === 'crop') cropPage(p, area);
  else if (choice === 'resize') {
    const text = await question('Canvas size in pixels, width x height. The picture stays at the top left.', [['Resize', true]], `${p.width} x ${p.height}`);
    if (text === null || page() !== p) return;
    const match = /^\s*(\d+)\s*[x, ]\s*(\d+)\s*$/i.exec(text);
    const width = match ? Number(match[1]) : 0;
    const height = match ? Number(match[2]) : 0;
    if (width < 1 || height < 1 || width > 8192 || height > 8192) toast('Give two numbers from 1 to 8192, such as 1280 x 720.');
    else resizePage(p, width, height);
  } else transformPage(p, choice);
}

$('btn-page-menu').addEventListener('click', pageMenu);

// ---------------------------------------------------------------- text editing

let textEdit = null; // {pageId, layerId, id, object, isNew}

function startText(l, object, isNew) {
  textEdit = { pageId: ui.pageId, layerId: l.id, id: object.id, object, isNew };
  editor.value = object.text;
  editor.hidden = false;
  placeEditor();
  requestRender();
  editor.focus({ preventScroll: true });
  tellDirty();
}

function placeEditor() {
  if (!textEdit) return;
  const o = textEdit.object;
  const size = textSize({ ...o, text: editor.value });
  editor.style.left = `${ui.panX + o.x * ui.zoom}px`;
  editor.style.top = `${ui.panY + o.y * ui.zoom}px`;
  editor.style.font = textFont(o.size);
  editor.style.lineHeight = String(LINE);
  editor.style.color = o.color;
  editor.style.width = `${size.w + o.size * 2}px`;
  editor.style.height = `${size.h}px`;
  editor.style.transform = `scale(${ui.zoom})`;
}

function finishText() {
  if (!textEdit) return;
  const edit = textEdit;
  textEdit = null;
  const text = editor.value.replace(/\s+$/, '');
  editor.hidden = true;
  editor.blur();
  const p = doc.pages.find((x) => x.id === edit.pageId);
  const l = p && p.layers.find((x) => x.id === edit.layerId);
  if (l && (edit.isNew ? text.trim() : text !== edit.object.text)) {
    change(() => {
      if (edit.isNew) l.objects.push({ ...edit.object, text });
      else if (text.trim()) replaceObject(l, { ...edit.object, text });
      else l.objects = l.objects.filter((o) => o.id !== edit.id);
    });
    if (text.trim()) remember(edit.object.color);
  }
  if (ui.tool === 'select' && text.trim()) ui.selection = { layerId: edit.layerId, id: edit.id };
  refresh();
  tellDirty();
}

editor.addEventListener('input', placeEditor);
// Focusing or typing in the text box must not scroll the stage away from the canvas.
stage.addEventListener('scroll', () => { stage.scrollLeft = 0; stage.scrollTop = 0; });
editor.addEventListener('blur', finishText);
editor.addEventListener('keydown', (event) => {
  if (event.key === 'Escape') {
    event.preventDefault();
    event.stopPropagation();
    finishText();
  }
});

// ---------------------------------------------------------------- pointer input

let drag = null;

function pressureOf(event) {
  return event.pointerType === 'pen' ? round(event.pressure * 100) / 100 : 0.5;
}

view.addEventListener('pointerdown', (event) => {
  if (drag) return;
  closePicker();
  const wasEditing = Boolean(textEdit);
  event.preventDefault();
  const focused = document.activeElement;
  if (document.activeElement && document.activeElement !== document.body) document.activeElement.blur();
  finishText();
  const p = page();
  if (!p || event.button < 0 || event.button > 2) return;
  const right = event.button === 2;
  const color = right ? ui.color2 : ui.color;
  const point = toPage(event);
  const id = event.pointerId;
  ui.at = { clientX: event.clientX, clientY: event.clientY };

  if (event.button === 1 || ui.space || ui.tool === 'pan') {
    drag = { id, kind: 'pan', x: event.clientX, y: event.clientY };
  } else if (wasEditing) {
    return;
  } else if (ui.tool === 'hide') {
    if (right) return;
    if (send.busy) {
      toast('Wait until the send is done, then hide.');
      return;
    }
    drag = { id, kind: 'hide', from: point, rect: null };
  } else if (ui.tool === 'pick') {
    pickColor(point, right ? 2 : 1);
    return;
  } else if (ui.tool === 'fill') {
    bucketFill(point, color);
    return;
  } else if (right && (ui.tool === 'area' || ui.tool === 'select')) {
    return;
  } else if (ui.tool === 'area') {
    if (ui.area && inside(ui.area, point)) {
      const l = drawableLayer();
      if (!l) return;
      const canvas = cropCanvas(composeLayer(p, l), ui.area);
      drag = { id, kind: 'lift', from: point, area: ui.area, canvas, dx: 0, dy: 0, live: { layerId: l.id, objects: [] } };
    } else {
      ui.area = null;
      drag = { id, kind: 'area', from: point };
    }
  } else if (ui.tool === 'select') {
    const found = selected();
    const handle = found && handleAt(found.object, point);
    const target = handle ? found : (found && found.object.type !== 'erase' && inside(bounds(found.object), point) && !objectAt(point)) ? found : objectAt(point);
    if (!target) {
      ui.selection = null;
      refresh();
      return;
    }
    ui.selection = { layerId: target.layer.id, id: target.object.id };
    ui.layerId = target.layer.id;
    drag = grab(id, target, handle, point);
    refresh();
  } else if (ui.tool === 'text') {
    const existing = objectAt(point, 'text');
    if (existing) {
      ui.layerId = existing.layer.id;
      startText(existing.layer, existing.object, false);
      refresh();
      return;
    }
    const l = drawableLayer();
    const size = madeSize('text');
    if (l) startText(l, { id: newId('o'), type: 'text', color, size, x: round(point.x), y: round(point.y - size * LINE / 2), text: '' }, true);
    return;
  } else if (ui.tool === 'pin' && shaping()) {
    // The second click sets the corner or the center; the third sets the size, as it is let go.
    const wait = shaping();
    if (!wait.anchor) shapeWait = { ...shapeWait, anchor: point };
    drag = { id, kind: 'shape', from: point, finish: Boolean(wait.anchor) };
  } else if (ui.tool === 'pin' && endHandle(point)) {
    // The handles of the number just made work with the number tool, and place nothing.
    const { found, handle } = endHandle(point);
    ui.layerId = found.layer.id;
    const row = numberRows.get(found.object.id);
    drag = grab(id, found, handle, point);
    if (row && row.input === focused) drag.refocus = found.object.id;
    refresh();
  } else {
    const l = drawableLayer();
    if (!l) return;
    const base = { id: newId('o'), type: ui.tool, color, size: madeSize(ui.tool) };
    if (ui.tool === 'box' || ui.tool === 'ellipse') Object.assign(base, shapeFill(ui.shapeStyle, right ? ui.color : ui.color2));
    let object;
    if (ui.tool === 'pin') {
      const number = 1 + Math.max(0, ...p.layers.flatMap((x) => x.objects).filter((o) => o.type === 'pin').map((o) => o.number || 0));
      object = { ...base, x: round(point.x), y: round(point.y), number };
    } else if (['pen', 'highlight', 'erase'].includes(ui.tool)) {
      if (ui.tool === 'erase') delete base.color;
      object = { ...base, points: [[round(point.x), round(point.y), pressureOf(event)]] };
    } else {
      object = { ...base, x1: round(point.x), y1: round(point.y), x2: round(point.x), y2: round(point.y) };
    }
    // For a number, the key held as the button goes down says how it ends: a box, a circle or an arrow.
    const shape = ui.tool !== 'pin' ? null : event.shiftKey ? 'box' : event.ctrlKey ? 'ellipse' : null;
    if (shape) {
      change(() => l.objects.push(object));
      remember(color);
      ui.selection = null;
      shapeWait = { pageId: p.id, layerId: l.id, object, kind: shape, at: undoStack[undoStack.length - 1], anchor: null };
      drag = { id, kind: 'shape', from: point, finish: false };
      refresh();
    } else {
      drag = { id, kind: 'draw', from: point, smooth: point, last: null, live: { layerId: l.id, objects: [object] } };
    }
  }
  view.setPointerCapture(id);
  requestRender();
});

view.addEventListener('pointermove', (event) => {
  ui.hover = toPage(event);
  ui.pointer = ui.hover;
  ui.at = { clientX: event.clientX, clientY: event.clientY };
  if (!drag || drag.id !== event.pointerId) {
    if (shapeWait || ['pen', 'highlight', 'erase'].includes(ui.tool)) requestRender();
    else refreshStatus();
    return;
  }
  const point = ui.hover;
  if (drag.kind === 'pan') {
    ui.panX += event.clientX - drag.x;
    ui.panY += event.clientY - drag.y;
    drag.x = event.clientX;
    drag.y = event.clientY;
    ui.fitted = false;
  } else if (drag.kind === 'hide') {
    drag.rect = hideRect(page(), drag.from, point);
  } else if (drag.kind === 'area') {
    const p = page();
    const x1 = Math.round(clamp(Math.min(point.x, drag.from.x), 0, p.width));
    const y1 = Math.round(clamp(Math.min(point.y, drag.from.y), 0, p.height));
    const x2 = Math.round(clamp(Math.max(point.x, drag.from.x), 0, p.width));
    const y2 = Math.round(clamp(Math.max(point.y, drag.from.y), 0, p.height));
    ui.area = x2 > x1 && y2 > y1 ? { x: x1, y: y1, w: x2 - x1, h: y2 - y1 } : null;
    refreshOptions();
  } else if (drag.kind === 'lift') {
    drag.dx = Math.round(point.x - drag.from.x);
    drag.dy = Math.round(point.y - drag.from.y);
    const a = drag.area;
    ui.area = { ...a, x: a.x + drag.dx, y: a.y + drag.dy };
    drag.live.objects = [areaErase(a), { type: 'image', canvas: drag.canvas, x: ui.area.x, y: ui.area.y }];
  } else if (drag.kind === 'move' || drag.kind === 'resize') {
    const dx = point.x - drag.from.x;
    const dy = point.y - drag.from.y;
    // A small slip while clicking is not a move.
    if (!drag.changed && Math.hypot(dx, dy) * ui.zoom < px(2)) return;
    if (!drag.changed) bakeForDrag(drag);
    drag.changed = true;
    const to = drag.offset ? { x: point.x + drag.offset.x, y: point.y + drag.offset.y } : point;
    replaceObject(drag.layer, drag.kind === 'move' ? moved(drag.object, dx, dy) : resized(drag.object, drag.handle, to, event.shiftKey));
  } else if (drag.kind !== 'shape') { // a shape's preview follows the pointer in render()
    const object = drag.live.objects[0];
    if (object.points) {
      const events = event.getCoalescedEvents ? event.getCoalescedEvents() : [];
      for (const e of events.length ? events : [event]) {
        const raw = toPage(e);
        drag.smooth = { x: drag.smooth.x + (raw.x - drag.smooth.x) * 0.65, y: drag.smooth.y + (raw.y - drag.smooth.y) * 0.65 };
        drag.last = [round(raw.x), round(raw.y), pressureOf(e)];
        object.points.push([round(drag.smooth.x), round(drag.smooth.y), pressureOf(e)]);
      }
    } else if (object.type === 'pin' && Math.hypot(point.x - drag.from.x, point.y - drag.from.y) * ui.zoom < px(8)) {
      delete object.x2; // still a click
      delete object.y2;
    } else {
      const from = object.type === 'pin' ? object : drag.from;
      const to = event.shiftKey ? snapped(from, point, object.type === 'pin' ? 'arrow' : object.type) : point;
      object.x2 = round(to.x);
      object.y2 = round(to.y);
    }
  }
  requestRender();
});

// Moving or resizing must not bring an erased part back. What is left of a cut object is a
// picture with corners of its own: the drag goes on from the nearest one, without a jump.
function bakeForDrag(d) {
  const object = baked(d.layer, d.object);
  if (object !== d.object && d.kind === 'resize') {
    const from = (h) => Math.hypot(h.x - d.from.x, h.y - d.from.y);
    const corner = handles(object).reduce((a, b) => (from(b) < from(a) ? b : a));
    d.handle = corner.name;
    d.offset = { x: corner.x - d.from.x, y: corner.y - d.from.y };
  }
  d.object = object;
}

function endDrag(event) {
  if (!drag || (event && drag.id !== event.pointerId)) return;
  const done = drag;
  drag = null;
  let placed = null; // a number just put down, whose text is asked for
  if (done.kind === 'hide') {
    // Only a button let go over the picture hides, and not for a slip of the hand.
    if (event && event.type === 'pointerup' && done.rect) {
      const to = toPage(event);
      if (Math.hypot(to.x - done.from.x, to.y - done.from.y) * ui.zoom >= px(4)) hideArea(hideRect(page(), done.from, to));
    }
  } else if (done.kind === 'lift' && (done.dx || done.dy)) {
    const l = page().layers.find((x) => x.id === done.live.layerId);
    const a = done.area;
    const key = canvasImage(done.canvas);
    if (l) change(() => l.objects.push(areaErase(a), imageObject(key, a.x + done.dx, a.y + done.dy, a.w, a.h)));
  } else if (done.kind === 'draw') {
    const object = done.live.objects[0];
    const p = page();
    const l = p && p.layers.find((x) => x.id === done.live.layerId);
    const tiny = 'x1' in object && Math.hypot(object.x2 - object.x1, object.y2 - object.y1) < 3;
    if (done.last) object.points.push(done.last); // Smoothing lags; end where the pointer was lifted.
    if (l && !tiny) {
      const made = settlePin(object);
      change(() => l.objects.push(made));
      if (object.color) remember(object.color);
      if (object.type === 'pin' && event && event.type === 'pointerup') {
        placed = object.id;
        ui.selection = { layerId: l.id, id: object.id };
        refresh();
      }
    }
  } else if (done.kind === 'shape') {
    const wait = event && event.type === 'pointerup' && shaping();
    const at = wait && toPage(event);
    // A press that was dragged counts as two clicks: where it started, and where it was let go.
    if (wait && (done.finish || Math.hypot(at.x - done.from.x, at.y - done.from.y) * ui.zoom >= px(8))) {
      if (!wait.anchor) shapeWait = { ...shapeWait, anchor: at };
      else {
        // No step of its own: the three clicks are undone together.
        shapeWait = null;
        const object = shaped(wait.object, wait.kind, wait.anchor, at);
        replaceObject(wait.layer, object);
        redoStack.length = 0;
        ui.selection = { layerId: wait.layerId, id: object.id };
        changed();
        placed = object.id;
      }
    }
  } else if ((done.kind === 'move' || done.kind === 'resize') && done.changed) {
    if (done.kind === 'resize') replaceObject(done.layer, settlePin(done.layer.objects.find((o) => o.id === done.object.id)));
    liftAboveErasers(done.layer, done.object.id);
    pushHistory(done.before);
    changed();
  }
  requestRender();
  if (placed || done.refocus) focusNumber(placed || done.refocus);
}

// The start of a move or a resize of an object by the pointer.
function grab(id, target, handle, point) {
  const made = { id, kind: handle ? 'resize' : 'move', handle: handle && handle.name, from: point, layer: target.layer, object: target.object, before: snapshot(), changed: false };
  if (handle && target.object.type === 'pin') {
    // The end being dragged keeps its distance from the pointer; a new tip starts under it.
    const end = handle.name.length === 2 ? handle : handle.name === 'number' ? target.object : tipOf(target.object) || point;
    made.offset = { x: end.x - point.x, y: end.y - point.y };
  }
  return made;
}

// A handle of the selected number that has an arrow, a box or a circle, if the point is on one.
function endHandle(point) {
  const found = selected();
  const handle = found && found.object.type === 'pin' && tipOf(found.object) && handleAt(found.object, point);
  return handle ? { found, handle } : null;
}

view.addEventListener('pointerup', endDrag);
view.addEventListener('pointercancel', endDrag);
view.addEventListener('lostpointercapture', endDrag);
view.addEventListener('pointerleave', () => {
  ui.hover = null;
  ui.pointer = null;
  requestRender();
});
view.addEventListener('contextmenu', (event) => event.preventDefault());

view.addEventListener('dblclick', (event) => {
  if (ui.tool !== 'select' || !page()) return;
  const found = objectAt(toPage(event), 'text');
  if (found) startText(found.layer, found.object, false);
});

stage.addEventListener('wheel', (event) => {
  event.preventDefault();
  const unit = event.deltaMode === 1 ? 16 : 1;
  if (event.ctrlKey || event.metaKey) {
    const rect = view.getBoundingClientRect();
    zoomTo(ui.zoom * Math.exp(-clamp(event.deltaY * unit, -100, 100) * 0.002), event.clientX - rect.left, event.clientY - rect.top);
    return;
  }
  const sideways = event.shiftKey && !event.deltaX;
  ui.panX -= (sideways ? event.deltaY : event.deltaX) * unit;
  ui.panY -= (sideways ? 0 : event.deltaY) * unit;
  ui.fitted = false;
  placeEditor();
  requestRender();
}, { passive: false });

// ---------------------------------------------------------------- tools, color and size

const toolSize = (tool) => ui.sizes[tool] || (SIZES[tool] || SIZES.pen)[2];
// Sizes are chosen as for a 720p page and made larger on a taller one, to look the same.
const pageScale = (p) => (p ? Math.max(1, p.height / 720) : 1);
const madeSize = (tool) => round(toolSize(tool) * pageScale(page()));

function setTool(tool) {
  finishText();
  endDrag();
  if (tool !== ui.tool) shapeWait = null;
  if (tool !== ui.tool && ui.tool !== 'pick') ui.lastTool = ui.tool;
  ui.tool = tool;
  if (tool !== 'select') ui.selection = null;
  view.style.cursor = { select: 'default', pan: 'grab', text: 'text' }[tool] || 'crosshair';
  refresh();
}

function hexToRgb(hex) {
  const match = /^#?([0-9a-f]{6})$/i.exec(hex || '');
  if (!match) return null;
  const n = parseInt(match[1], 16);
  return [n >> 16, (n >> 8) & 255, n & 255];
}

const rgbToHex = (rgb) => '#' + rgb.map((v) => Math.round(v).toString(16).padStart(2, '0')).join('');

function rgbToHsv([r, g, b]) {
  const max = Math.max(r, g, b);
  const d = max - Math.min(r, g, b);
  let h = 0;
  if (d) {
    if (max === r) h = ((g - b) / d + 6) % 6;
    else if (max === g) h = (b - r) / d + 2;
    else h = (r - g) / d + 4;
  }
  return { h: h * 60, s: max ? d / max : 0, v: max / 255 };
}

function hsvToRgb({ h, s, v }) {
  const f = (n) => {
    const k = (n + h / 60) % 6;
    return 255 * v * (1 - s * clamp(Math.min(k, 4 - k), 0, 1));
  };
  return [f(5), f(3), f(1)];
}

let hsv = rgbToHsv(hexToRgb(ui.color) || [229, 56, 59]);

const slotColor = () => (ui.slot === 2 ? ui.color2 : ui.color);
const shapeFill = (style, color) => ({ fill: style === 'outline' ? undefined : color, outline: style === 'filled' ? false : undefined });

// Sets color 1 or 2, whichever is chosen, and recolors the selected object with it: color 1
// its line or text, color 2 its fill.
function setColor(hex, keepHsv) {
  const value = hex.toLowerCase();
  const field = ui.slot === 2 ? 'color2' : 'color';
  ui[field] = value;
  if (!keepHsv) hsv = rgbToHsv(hexToRgb(value));
  store(field, value);
  const found = selected();
  const part = ui.slot === 2 ? 'fill' : 'color';
  if (found && found.object[part] && found.object[part] !== value) {
    change(() => replaceObject(found.layer, { ...found.object, [part]: value }), part + found.object.id);
  }
  if (textEdit && ui.slot === 1) {
    textEdit.object = { ...textEdit.object, color: value };
    placeEditor();
  }
  refreshOptions();
}

function chooseSlot(slot) {
  ui.slot = slot;
  hsv = rgbToHsv(hexToRgb(slotColor()) || [0, 0, 0]);
}

function swapColors() {
  finishText();
  [ui.color, ui.color2] = [ui.color2, ui.color];
  store('color', ui.color);
  store('color2', ui.color2);
  chooseSlot(ui.slot);
  refreshOptions();
}

function remember(color) {
  ui.recent = [color, ...ui.recent.filter((c) => c !== color)].slice(0, 6);
  store('recent', ui.recent);
  refreshOptions();
}

function swatch(color) {
  const button = document.createElement('button');
  button.className = 'swatch';
  button.style.backgroundColor = color; // a color only: it can never load anything
  button.title = `Color ${color}`;
  button.setAttribute('aria-label', `Color ${color}`);
  button.addEventListener('click', () => setColor(color));
  return button;
}

let shownRecent = '';

function refreshOptions() {
  const found = selected();
  $('color-chip').style.backgroundColor = found && found.object.color ? found.object.color : ui.color;
  $('color2-chip').style.backgroundColor = found && found.object.fill ? found.object.fill : ui.color2;
  $('btn-color').setAttribute('aria-pressed', String(ui.slot === 1));
  $('btn-color2').setAttribute('aria-pressed', String(ui.slot === 2));
  const kind = found ? found.object.type : ui.tool;
  $('shape-label').hidden = kind !== 'box' && kind !== 'ellipse';
  const object = found && found.object;
  $('shape-style').value = object && (kind === 'box' || kind === 'ellipse')
    ? (!object.fill ? 'outline' : object.outline === false ? 'filled' : 'both') : ui.shapeStyle;
  $('tolerance-label').hidden = ui.tool !== 'fill';
  $('hide-hint').hidden = ui.tool !== 'hide';
  $('tolerance').value = ui.tolerance;
  $('tolerance-value').textContent = String(ui.tolerance);
  const recent = ui.recent.filter((c) => hexToRgb(c));
  if (shownRecent !== recent.join()) {
    shownRecent = recent.join();
    $('recent').replaceChildren(...recent.map(swatch));
  }

  const sized = found ? found.object.type : ui.tool;
  const range = SIZES[sized];
  const size = $('size');
  size.disabled = !range;
  if (range) {
    const value = found && found.object.size ? round(found.object.size / pageScale(page())) : toolSize(sized);
    size.min = range[0];
    size.max = Math.max(range[1], value);
    size.value = value;
    $('size-value').textContent = String(Math.round(value));
  } else {
    $('size-value').textContent = '';
  }

  $('sv').style.background = `linear-gradient(to top, #000, transparent), linear-gradient(to right, #fff, hsl(${hsv.h} 100% 50%))`;
  Object.assign($('sv').firstElementChild.style, { left: `${hsv.s * 100}%`, top: `${(1 - hsv.v) * 100}%` });
  $('hue').firstElementChild.style.left = `${hsv.h / 3.6}%`;
  $('sv').setAttribute('aria-valuetext', slotColor());
  $('hue').setAttribute('aria-valuenow', String(Math.round(hsv.h)));
  if (document.activeElement !== $('hex')) $('hex').value = slotColor();
  refreshStatus();
}

$('size').addEventListener('input', () => {
  const value = Number($('size').value);
  const found = selected();
  const type = found ? found.object.type : ui.tool;
  if (!SIZES[type]) return;
  ui.sizes[type] = value;
  store('sizes', ui.sizes);
  if (found) change(() => replaceObject(found.layer, { ...found.object, size: round(value * pageScale(page())) }), 'size' + found.object.id);
  refreshOptions();
  requestRender();
});

function setHsv(next) {
  hsv = next;
  setColor(rgbToHex(hsvToRgb(hsv)), true);
}

// Press and drag on an element: `apply` gets the place as shares of its width and height, `done`
// runs on letting go.
function dragArea(element, apply, done) {
  const move = (event) => {
    const rect = element.getBoundingClientRect();
    apply(clamp((event.clientX - rect.left) / rect.width, 0, 1), clamp((event.clientY - rect.top) / rect.height, 0, 1), event);
  };
  element.addEventListener('pointerdown', (event) => {
    event.preventDefault();
    element.setPointerCapture(event.pointerId);
    move(event);
  });
  element.addEventListener('pointermove', (event) => {
    if (element.hasPointerCapture(event.pointerId)) move(event);
  });
  if (done) element.addEventListener('pointerup', done);
}

const rememberColor = () => remember(slotColor());
dragArea($('sv'), (x, y) => setHsv({ h: hsv.h, s: x, v: 1 - y }), rememberColor);
dragArea($('hue'), (x) => setHsv({ ...hsv, h: Math.min(359.9, x * 360) }), rememberColor);

const ARROWS = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] };

for (const id of ['sv', 'hue']) {
  $(id).addEventListener('keydown', (event) => {
    const move = ARROWS[event.key];
    if (!move) return;
    event.preventDefault();
    event.stopPropagation();
    const amount = event.shiftKey ? 10 : 2;
    if (id === 'hue') setHsv({ ...hsv, h: (hsv.h + (move[0] - move[1]) * amount + 360) % 360 });
    else setHsv({ h: hsv.h, s: clamp(hsv.s + move[0] * amount / 100, 0, 1), v: clamp(hsv.v - move[1] * amount / 100, 0, 1) });
  });
}

$('hex').addEventListener('input', () => {
  const rgb = hexToRgb($('hex').value.trim());
  if (rgb) setColor(rgbToHex(rgb));
});
$('hex').addEventListener('change', () => {
  remember(slotColor());
  $('hex').value = slotColor();
});

function closePicker() {
  if ($('picker').hidden) return;
  $('picker').hidden = true;
  $('btn-color').setAttribute('aria-expanded', 'false');
  $('btn-color2').setAttribute('aria-expanded', 'false');
}

for (const [id, slot] of [['btn-color', 1], ['btn-color2', 2]]) {
  $(id).addEventListener('click', () => {
    const open = $('picker').hidden || ui.slot !== slot;
    closePicker();
    chooseSlot(slot);
    $('picker').hidden = !open;
    $(id).setAttribute('aria-expanded', String(open));
    refreshOptions();
  });
}

document.addEventListener('pointerdown', (event) => {
  if (!event.target.closest('#picker, #btn-color, #btn-color2')) closePicker();
});

$('btn-swap').addEventListener('click', swapColors);

$('shape-style').addEventListener('change', () => {
  ui.shapeStyle = $('shape-style').value;
  store('shapeStyle', ui.shapeStyle);
  const found = selected();
  if (found && (found.object.type === 'box' || found.object.type === 'ellipse')) {
    change(() => replaceObject(found.layer, { ...found.object, ...shapeFill(ui.shapeStyle, found.object.fill || ui.color2) }));
  }
  $('shape-style').blur();
});

$('tolerance').addEventListener('input', () => {
  ui.tolerance = Number($('tolerance').value);
  store('tolerance', ui.tolerance);
  refreshOptions();
});

function pickColor(point, slot) {
  const p = page();
  if (point.x < 0 || point.y < 0 || point.x >= p.width || point.y >= p.height) return;
  const pixel = flatten(p, { x: Math.floor(point.x), y: Math.floor(point.y), w: 1, h: 1 }).getContext('2d').getImageData(0, 0, 1, 1).data;
  const hex = rgbToHex([pixel[0], pixel[1], pixel[2]]);
  const before = ui.slot;
  chooseSlot(slot);
  setColor(hex);
  chooseSlot(before);
  remember(hex);
  setTool(ui.lastTool === 'pick' ? 'pen' : ui.lastTool);
}

// ---------------------------------------------------------------- dialogs and messages

let toastTimer = null;

function toast(message) {
  $('toast').textContent = message;
  $('toast').hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { $('toast').hidden = true; }, 3500);
}

// A question in a dialog. Resolves with the chosen button's value (and the typed text if
// `input` is given), or null when dismissed.
function question(text, buttons, input) {
  const dialog = $('dlg-ask');
  if (dialog.open) return Promise.resolve(null);
  const field = $('dlg-ask-input');
  $('dlg-ask-text').textContent = text;
  field.hidden = input === undefined;
  field.value = input || '';
  dialog.returnValue = '';
  return new Promise((resolve) => {
    let answer = null;
    const finish = (value) => {
      answer = input === undefined || value === null ? value : field.value.trim();
      dialog.close();
    };
    $('dlg-ask-actions').replaceChildren(...[['Cancel', null], ...buttons].map(([label, value], i) => {
      const button = document.createElement('button');
      button.textContent = label;
      if (i === buttons.length) button.className = 'primary';
      button.addEventListener('click', () => finish(value));
      return button;
    }));
    field.onkeydown = (event) => {
      if (event.key === 'Enter') {
        event.preventDefault();
        finish(buttons[buttons.length - 1][1]);
      }
    };
    dialog.addEventListener('close', () => resolve(answer), { once: true });
    dialog.showModal();
    if (input !== undefined) field.select();
  });
}

const confirmed = async (text, label) => (await question(text, [[label, true]])) === true;

// ---------------------------------------------------------------- pages

const views = new Map(); // page ID -> the zoom, scroll and layer it was left with

// Keeps how the open page is being looked at, before another is shown.
function saveView() {
  const p = page();
  if (p) views.set(p.id, { zoom: ui.zoom, panX: ui.panX, panY: ui.panY, fitted: ui.fitted, layerId: ui.layerId, size: `${p.width} ${p.height}` });
}

// Puts the page that is now open back as it was left, and lets go of the other pages' layer
// canvases: a 4K screenshot holds about 66 MB of them.
function restoreView(layerId) {
  const p = page();
  for (const key of [...layerCache.keys()]) if (!p || !key.startsWith(`${p.id}/`)) layerCache.delete(key);
  const seen = p && views.get(p.id);
  if (p) {
    const open = p.layers.find((l) => l.id === (seen ? seen.layerId : layerId))
      || [...p.layers].reverse().find((l) => !l.locked && l.visible) || p.layers[p.layers.length - 1];
    ui.layerId = open ? open.id : null;
  }
  if (seen && !seen.fitted && seen.size === `${p.width} ${p.height}`) {
    Object.assign(ui, { zoom: seen.zoom, panX: seen.panX, panY: seen.panY, fitted: false });
  } else fit();
}

function showPage(id) {
  finishText();
  endDrag();
  shapeWait = null;
  saveView();
  ui.pageId = id;
  ui.selection = null;
  ui.area = null;
  restoreView();
  refresh();
}

const newLayer = (name, extra) => ({ id: newId('l'), name, visible: true, locked: false, opacity: 1, image: null, objects: [], ...extra });

function makePage(name, width, height, imageKey) {
  const layers = [newLayer('Drawing')];
  if (imageKey) layers.unshift(newLayer('Screenshot', { locked: true, image: imageKey }));
  return { id: newId('p'), name, width, height, layers };
}

function addPages(pages) {
  if (!pages.length) return;
  finishText();
  change(() => doc.pages.push(...pages));
  showPage(pages[0].id);
}

const addBlankPage = () => addPages([makePage(`page ${doc.pages.length + 1}`, 1280, 720)]);

// `captured` is given for captures: their names stay whole, and it says which request of the
// AI's they answer, if one.
async function addPictures(blobs, names, captured) {
  const target = doc;
  const pages = [];
  for (let i = 0; i < blobs.length; i += 1) {
    try {
      const entry = await addBlob(blobs[i]);
      let name = names[i] || `picture ${doc.pages.length + i + 1}`;
      if (!captured) name = name.replace(/\.[a-z]+$/i, ''); // a file's ending
      const made = makePage(name, entry.img.naturalWidth, entry.img.naturalHeight, entry.key);
      if (captured && captured.request) made.capture = captured.request;
      pages.push(made);
    } catch (error) {
      toast(error.message);
    }
  }
  if (doc === target) addPages(pages);
}

// `at` is where its top left goes; without it the picture is centred.
async function pasteIntoLayer(blob, at) {
  const p = page();
  const l = drawableLayer();
  if (!l) return;
  const entry = await addBlob(blob);
  if (page() !== p || !p.layers.includes(l)) return;
  const scale = Math.min(1, p.width / entry.img.naturalWidth, p.height / entry.img.naturalHeight);
  const width = round(entry.img.naturalWidth * scale);
  const height = round(entry.img.naturalHeight * scale);
  const object = imageObject(entry.key, round(at ? at.x : (p.width - width) / 2), round(at ? at.y : (p.height - height) / 2), width, height);
  setTool('select');
  change(() => l.objects.push(object));
  ui.selection = { layerId: l.id, id: object.id };
  refresh();
}

async function renamePage() {
  const p = page();
  if (!p) return;
  const name = await question('Page name', [['Rename', true]], p.name);
  const current = doc.pages.find((x) => x.id === p.id);
  if (name && current && name !== current.name) change(() => { current.name = name; });
}

async function deletePage() {
  const p = page();
  if (!p) return;
  const content = Boolean(p.note) || p.layers.some((l) => l.image || l.objects.length);
  if (content && !(await confirmed(`Delete the page "${p.name}"? Undo brings it back.`, 'Delete'))) return;
  const index = doc.pages.findIndex((x) => x.id === p.id);
  if (index < 0) return;
  change(() => doc.pages.splice(index, 1));
  const next = doc.pages[Math.min(index, doc.pages.length - 1)];
  showPage(next ? next.id : null);
}

// ---------------------------------------------------------------- review strip

const cards = new Map(); // page ID -> the elements of its card
let shownPage = null;

function element(tag, className) {
  const made = document.createElement(tag);
  made.className = className;
  return made;
}

function movePage(id, to) {
  const from = doc.pages.findIndex((p) => p.id === id);
  if (from < 0 || to < 0 || to >= doc.pages.length || to === from) return;
  finishText();
  change(() => doc.pages.splice(to, 0, ...doc.pages.splice(from, 1)));
}

// Press and move to put the children of a list, each with a data-id, in another order: the cards
// of the strip and the rows of the layers. `move(id, to)` gets the place the child should end up
// at. A finger or pen that scrolls instead takes the pointer over, which cancels the drag.
function sortable(list, scroller, horizontal, move) {
  list.addEventListener('pointerdown', (down) => {
    if (down.button !== 0 || !down.isPrimary || down.target.closest('input')) return;
    const item = down.target.closest('[data-id]');
    if (!item) return;
    const { id } = item.dataset;
    let at = down;
    let dragging = false;
    let cancelled = false;
    let to = null;
    let frame = 0;
    const unmark = () => {
      for (const child of list.children) child.classList.remove('dragging', 'drop', 'drop-after');
    };
    // Marks where the child would land. Off to the side of the list it lands nowhere.
    const mark = () => {
      unmark();
      to = null;
      const others = [...list.children];
      const from = others.findIndex((child) => child.dataset.id === id);
      if (from < 0) return;
      const [dragged] = others.splice(from, 1);
      dragged.classList.add('dragging');
      const box = scroller.getBoundingClientRect();
      const across = horizontal ? at.clientY : at.clientX;
      if (across < (horizontal ? box.top : box.left) || across > (horizontal ? box.bottom : box.right)) return;
      to = others.filter((child) => {
        const r = child.getBoundingClientRect();
        return horizontal ? r.left + r.width / 2 < at.clientX : r.top + r.height / 2 < at.clientY;
      }).length;
      if (to === from) return;
      if (to < others.length) others[to].classList.add('drop');
      else others[to - 1].classList.add('drop-after');
    };
    const autoScroll = () => {
      const box = scroller.getBoundingClientRect();
      const along = horizontal ? at.clientX : at.clientY;
      let by = 0;
      if (along < (horizontal ? box.left : box.top) + px(32)) by = -px(10);
      else if (along > (horizontal ? box.right : box.bottom) - px(32)) by = px(10);
      if (by && to !== null) {
        scroller[horizontal ? 'scrollLeft' : 'scrollTop'] += by;
        mark();
      }
      frame = requestAnimationFrame(autoScroll);
    };
    const stop = () => {
      cancelled = true;
      cancelAnimationFrame(frame);
      unmark();
    };
    const onMove = (event) => {
      if (event.pointerId !== down.pointerId) return;
      at = event;
      if (cancelled) return;
      if (!dragging) {
        if (Math.hypot(at.clientX - down.clientX, at.clientY - down.clientY) < 6) return;
        dragging = true;
        list.setPointerCapture(down.pointerId);
        frame = requestAnimationFrame(autoScroll);
      }
      mark();
    };
    const onKey = (event) => {
      if (event.key !== 'Escape' || !dragging) return;
      event.preventDefault();
      event.stopPropagation();
      stop();
    };
    const end = (event) => {
      if (event.pointerId !== down.pointerId) return;
      window.removeEventListener('pointermove', onMove);
      window.removeEventListener('pointerup', end);
      window.removeEventListener('pointercancel', end);
      window.removeEventListener('keydown', onKey, true);
      const drop = event.type === 'pointerup' && !cancelled && dragging ? to : null;
      stop();
      if (dragging && event.type === 'pointerup') {
        // The click that follows a drag opens and toggles nothing.
        const swallow = (click) => {
          click.preventDefault();
          click.stopPropagation();
        };
        window.addEventListener('click', swallow, true);
        setTimeout(() => window.removeEventListener('click', swallow, true));
      }
      if (drop !== null) move(id, drop);
    };
    window.addEventListener('pointermove', onMove);
    window.addEventListener('pointerup', end);
    window.addEventListener('pointercancel', end);
    window.addEventListener('keydown', onKey, true);
  });
}

function makeCard(id) {
  const card = {
    root: element('div', 'card'), tick: document.createElement('input'), open: element('button', 'card-open'),
    name: element('span', 'card-name'), signs: element('span', 'card-signs'), note: element('span', 'card-note'),
    shot: element('span', 'shot'), canvas: document.createElement('canvas'), drawn: null,
    state: element('span', 'card-state'),
  };
  card.root.setAttribute('role', 'listitem');
  card.root.dataset.id = id;
  card.tick.type = 'checkbox';
  card.open.type = 'button';
  const title = element('span', 'card-title');
  title.append(card.name, card.signs);
  card.canvas.width = card.canvas.height = 0;
  card.canvas.setAttribute('aria-hidden', 'true');
  card.shot.append(card.canvas);
  card.open.append(card.shot, title, card.note, card.state);
  card.root.append(card.tick, card.open);
  card.open.addEventListener('click', () => { if (id !== ui.pageId) showPage(id); });
  card.open.addEventListener('dblclick', renamePage);
  card.tick.addEventListener('change', () => {
    const p = doc.pages.find((x) => x.id === id);
    if (!p) return;
    p.tick = card.tick.checked;
    markDirty();
    refreshPages();
  });
  cards.set(id, card);
  return card;
}

function revealCard() {
  const list = $('pages');
  const card = cards.get(ui.pageId);
  if (!card) return;
  // By hand: scrollIntoView would also move the page around the strip.
  const box = list.getBoundingClientRect();
  const at = card.root.getBoundingClientRect();
  if (at.left < box.left) list.scrollLeft -= box.left - at.left;
  else if (at.right > box.right) list.scrollLeft += at.right - box.right;
}

function sign(text, label, className) {
  const made = element('span', className || '');
  made.textContent = text;
  made.title = label;
  made.setAttribute('role', 'img');
  made.setAttribute('aria-label', label);
  return made;
}

// Cards are kept and moved only when the order changes, so a click that also finishes a text
// still lands, and focus and thumbnails stay.
function refreshPages() {
  const list = $('pages');
  const focused = list.contains(document.activeElement) ? document.activeElement : null;
  for (const [id, card] of cards) {
    if (doc.pages.some((p) => p.id === id)) continue;
    card.root.remove();
    cards.delete(id);
  }
  let moved = false;
  doc.pages.forEach((p, i) => {
    const card = cards.get(p.id) || makeCard(p.id);
    if (list.children[i] !== card.root) {
      list.insertBefore(card.root, list.children[i] || null);
      moved = true;
    }
    const current = p.id === ui.pageId;
    card.root.classList.toggle('current', current);
    if (current) card.open.setAttribute('aria-current', 'page');
    else card.open.removeAttribute('aria-current');
    card.open.title = p.name;
    card.name.textContent = p.name;
    card.note.textContent = p.note || '';
    card.tick.checked = isTicked(p);
    card.tick.title = 'Include in Send ticked';
    card.tick.setAttribute('aria-label', `Include ${p.name} in Send ticked`);
    const signs = [];
    if (isMarked(p)) signs.push(sign('\u270e', 'Drawn on'));
    if ((p.note || '').trim()) signs.push(sign('\u2261', 'Has a note'));
    if (unchangedSinceSent(p)) signs.push(sign('\u2713', `Sent as number ${p.sent.send}`));
    else if (p.sent) signs.push(sign('\u21bb', `Edited since send ${p.sent.send}`, 'edited'));
    card.signs.replaceChildren(...signs);
    showCardState(card, p);
  });
  if (focused && document.activeElement !== focused && focused.isConnected) focused.focus({ preventScroll: true });
  if (moved || shownPage !== ui.pageId) {
    shownPage = ui.pageId;
    revealCard();
  }
  $('btn-page-rename').disabled = $('btn-page-delete').disabled = $('btn-page-menu').disabled = !page();
  refreshNote();
  refreshSend();
  scheduleThumbs();
}

// The note box remembers which page it shows, and writes to that one only.
function refreshNote() {
  const p = page();
  const box = $('page-note');
  const id = p ? p.id : '';
  const note = (p && p.note) || '';
  $('page-note-label').textContent = p ? `Note for ${p.name}` : 'Note for the screenshot';
  box.disabled = !p;
  if (box.dataset.page !== id || box.value !== note) {
    box.dataset.page = id;
    box.value = note;
  }
}

$('page-note').addEventListener('input', () => {
  const p = doc.pages.find((x) => x.id === $('page-note').dataset.page);
  if (!p) return;
  p.note = $('page-note').value;
  markDirty();
  refreshPages();
});

let thumbTimer = null;

function scheduleThumbs(delay = 300) {
  clearTimeout(thumbTimer);
  thumbTimer = setTimeout(drawThumbs, delay);
}

// Draws one thumbnail that is out of date, then comes back for the next, so the page stays
// responsive. Nothing is drawn while the strip is closed or the pointer is down.
function drawThumbs() {
  if (!$('strip').classList.contains('open')) return;
  if (drag) {
    scheduleThumbs();
    return;
  }
  const dpr = window.devicePixelRatio || 1;
  for (const p of doc.pages) {
    const card = cards.get(p.id);
    if (!card) continue;
    const scale = Math.min(card.shot.clientWidth / p.width, card.shot.clientHeight / p.height);
    if (!(scale > 0)) continue;
    const width = Math.max(1, Math.round(p.width * scale * dpr));
    const height = Math.max(1, Math.round(p.height * scale * dpr));
    // What the picture depends on, compared by reference.
    const now = [width, height, p.width, p.height];
    for (const l of p.layers) {
      if (!l.visible) continue;
      const base = l.image && images.get(l.image);
      now.push(l.opacity, l.image, Boolean(base && base.loaded));
      for (const o of l.objects) now.push(o, o.type === 'image' && Boolean(images.get(o.image) && images.get(o.image).loaded));
    }
    if (card.drawn && card.drawn.length === now.length && card.drawn.every((v, i) => v === now[i])) continue;
    const full = flattenOnce(p);
    card.canvas.width = width;
    card.canvas.height = height;
    card.canvas.style.width = `${width / dpr}px`;
    card.canvas.style.height = `${height / dpr}px`;
    const ctx = card.canvas.getContext('2d');
    ctx.imageSmoothingQuality = 'high';
    ctx.drawImage(full, 0, 0, width, height);
    full.width = full.height = 0;
    card.drawn = now;
    scheduleThumbs(0);
    return;
  }
}

const STRIP_REM = [7, 30]; // the least and most height

function setStripHeight(rem) {
  const value = clamp(Math.round(rem * 10) / 10, ...STRIP_REM);
  $('strip').style.setProperty('--strip-h', `${value}rem`);
  store('stripHeight', value);
  scheduleThumbs();
}

function setStrip(open) {
  const label = open ? 'Collapse the review strip' : 'Expand the review strip';
  $('strip').classList.toggle('open', open);
  $('btn-strip').setAttribute('aria-expanded', String(open));
  $('btn-strip').setAttribute('aria-label', label);
  $('btn-strip').title = label;
  $('btn-strip').textContent = open ? '\u25be' : '\u25b8';
  // As with the side panel, the choice made in a wider window is the one remembered.
  if (!document.documentElement.classList.contains('tiny')) store('stripOpen', open);
  scheduleThumbs(0);
}

$('btn-strip').addEventListener('click', () => setStrip(!$('strip').classList.contains('open')));
$('strip-grip').addEventListener('pointerdown', (event) => {
  event.preventDefault();
  const grip = $('strip-grip');
  const from = event.clientY;
  const height = $('strip').getBoundingClientRect().height;
  const move = (e) => setStripHeight((height + e.clientY - from) / px(16));
  const end = () => {
    for (const type of ['pointerup', 'pointercancel', 'lostpointercapture']) grip.removeEventListener(type, end);
    grip.removeEventListener('pointermove', move);
  };
  grip.setPointerCapture(event.pointerId);
  grip.addEventListener('pointermove', move);
  for (const type of ['pointerup', 'pointercancel', 'lostpointercapture']) grip.addEventListener(type, end);
});
$('strip-grip').addEventListener('keydown', (event) => {
  const by = { ArrowUp: -1, ArrowDown: 1 }[event.key];
  if (!by) return;
  event.preventDefault();
  event.stopPropagation();
  setStripHeight($('strip').getBoundingClientRect().height / px(16) + by);
});
// A mouse wheel moves along the row.
$('pages').addEventListener('wheel', (event) => {
  if (!event.deltaX) $('pages').scrollLeft += event.deltaY;
}, { passive: true });
sortable($('pages'), $('pages'), true, movePage);
$('btn-page-add').addEventListener('click', addBlankPage);
$('btn-page-rename').addEventListener('click', renamePage);
$('btn-page-delete').addEventListener('click', deletePage);

// ---------------------------------------------------------------- the numbers' text

const numberRows = new Map(); // pin ID -> the elements of its row
const pinSeen = new WeakMap(); // pin -> whether the eraser has left enough of it to list
let markedRow = null;
let openedForNumber = false; // the panel was opened to type in, and closes again after

function findPin(id) {
  const p = page();
  for (const l of p ? p.layers : []) {
    const object = l.objects.find((o) => o.id === id && o.type === 'pin');
    if (object) return { layer: l, object };
  }
  return null;
}

// Working out what is erased draws the pin, so it is only done where an eraser or the edge of the
// page could have taken it, and once for each state of that.
function stillThere(p, l, i) {
  const o = l.objects[i];
  const later = l.objects.slice(i + 1).filter((x) => x.type === 'erase');
  const r = o.size / 2;
  if (!later.length && o.x >= r && o.y >= r && o.x <= p.width - r && o.y <= p.height - r) return true;
  const key = `${p.width} ${p.height} ${later.map((x) => x.id).join()}`;
  let seen = pinSeen.get(o);
  if (!seen || seen.key !== key) {
    seen = { key, shows: pinShows(p, later, o) };
    pinSeen.set(o, seen);
  }
  return seen.shows;
}

// Every number of the page that is not erased, those on hidden layers too.
function listedPins(p) {
  const found = [];
  for (const l of p ? p.layers : []) {
    l.objects.forEach((o, i) => { if (o.type === 'pin' && stillThere(p, l, i)) found.push({ layer: l, object: o }); });
  }
  return found.sort((a, b) => a.object.number - b.object.number);
}

// Scrolls only the boxes around the element: the window itself must not move.
function revealIn(el, box) {
  const at = el.getBoundingClientRect();
  const within = box.getBoundingClientRect();
  if (at.top < within.top) box.scrollTop -= within.top - at.top;
  else if (at.bottom > within.bottom) box.scrollTop += at.bottom - within.bottom;
}

function revealRow(row) {
  revealIn(row.root, $('numbers'));
  revealIn(row.root, $('panel'));
}

// Selects the number on the picture and brings it into view.
function choosePin(id) {
  finishText();
  const found = findPin(id);
  if (!found) return;
  ui.selection = { layerId: found.layer.id, id };
  const o = found.object;
  const x = ui.panX + o.x * ui.zoom;
  const y = ui.panY + o.y * ui.zoom;
  const margin = px(24);
  // A panel that lies over the canvas hides that side of it.
  const covered = narrow && !document.body.classList.contains('no-panel') ? $('panel').offsetWidth : 0;
  const width = Math.max(margin * 2, stage.clientWidth - covered);
  if (x < margin || y < margin || x > width - margin || y > stage.clientHeight - margin) {
    ui.panX = width / 2 - o.x * ui.zoom;
    ui.panY = stage.clientHeight / 2 - o.y * ui.zoom;
    ui.fitted = false;
  }
  refreshNumbers();
  refreshStatus();
  requestRender();
}

function focusNumber(id) {
  const row = numberRows.get(id);
  if (!row) return;
  if (document.body.classList.contains('no-panel')) {
    togglePanel(true);
    openedForNumber = true;
  }
  row.input.focus({ preventScroll: true });
  revealRow(row);
}

// Esc or Enter in a number's text: back to the canvas, with the tool as it was.
function leaveNumber(input) {
  input.blur();
  if (openedForNumber) togglePanel(false);
  openedForNumber = false;
}

function deletePin(id) {
  const found = findPin(id);
  if (!found || found.layer.locked) return;
  const order = [...$('numbers').children].map((item) => item.dataset.id);
  const next = order[order.indexOf(id) + 1] || order[order.indexOf(id) - 1];
  change(() => { found.layer.objects = found.layer.objects.filter((o) => o.id !== id); });
  if (ui.selection && ui.selection.id === id) ui.selection = null;
  refresh();
  const row = numberRows.get(next);
  if (row) row.remove.focus();
}

function makeNumberRow(id) {
  const row = {
    root: document.createElement('li'), badge: element('button', 'badge'), input: document.createElement('input'),
    remove: element('button', 'icon'), why: element('span', 'why'), typed: false,
  };
  row.root.dataset.id = id;
  row.badge.type = row.remove.type = 'button';
  row.input.type = 'text';
  row.input.maxLength = 500;
  row.input.autocomplete = 'off';
  row.remove.textContent = '\u00d7';
  row.root.append(row.badge, row.input, row.remove, row.why);
  row.root.addEventListener('click', (event) => { if (!row.remove.contains(event.target)) choosePin(id); });
  row.input.addEventListener('focus', () => {
    row.typed = false;
    choosePin(id);
  });
  row.input.addEventListener('blur', () => { row.typed = false; });
  row.input.addEventListener('input', () => {
    // A number's text is one line: tabs and other control characters, as pasted, become spaces.
    const typed = row.input.value.replace(/[\u0000-\u001f\u007f-\u009f\u2028\u2029]/g, ' ');
    if (typed !== row.input.value) {
      const { selectionStart, selectionEnd } = row.input;
      row.input.value = typed;
      row.input.setSelectionRange(selectionStart, selectionEnd);
    }
    const found = findPin(id);
    if (!found || (found.object.text || '') === row.input.value) return;
    // One undo step for each visit to the field.
    if (!row.typed) pushHistory(snapshot());
    row.typed = true;
    const { text, ...rest } = found.object;
    replaceObject(found.layer, row.input.value ? { ...rest, text: row.input.value } : rest);
    changed();
  });
  row.input.addEventListener('keydown', (event) => {
    if ((event.key !== 'Enter' && event.key !== 'Escape') || event.isComposing) return;
    event.preventDefault();
    event.stopPropagation();
    leaveNumber(row.input);
  });
  row.remove.addEventListener('click', () => deletePin(id));
  numberRows.set(id, row);
  return row;
}

function refreshNumbers() {
  const p = page();
  const pins = listedPins(p);
  const list = $('numbers');
  $('numbers-part').hidden = !pins.length;
  $('numbers-title').textContent = p ? `Numbers on ${p.name}` : '';
  const wanted = new Set(pins.map((pin) => pin.object.id));
  for (const [id, row] of numberRows) {
    if (wanted.has(id)) continue;
    row.root.remove();
    numberRows.delete(id);
  }
  let chosen = null;
  pins.forEach(({ layer: l, object: o }, i) => {
    const row = numberRows.get(o.id) || makeNumberRow(o.id);
    // Moved only when out of place, so that the field being typed in keeps its focus.
    if (list.children[i] !== row.root) list.insertBefore(row.root, list.children[i] || null);
    const selectedHere = Boolean(ui.selection && ui.selection.id === o.id);
    if (selectedHere) chosen = o.id;
    row.root.classList.toggle('selected', selectedHere);
    row.root.classList.toggle('unsent', !l.visible);
    row.badge.textContent = String(o.number);
    row.badge.style.background = o.color;
    row.badge.style.color = pinContrast(o);
    row.badge.setAttribute('aria-label', `Show number ${o.number} on the picture`);
    row.input.setAttribute('aria-label', `Text for number ${o.number}`);
    if (row.input.value !== (o.text || '')) row.input.value = o.text || '';
    row.remove.disabled = l.locked;
    row.remove.title = l.locked ? 'Its layer is locked' : `Delete number ${o.number}`;
    row.remove.setAttribute('aria-label', `Delete number ${o.number}`);
    row.why.textContent = !l.visible ? 'On a hidden layer: not sent' : l.locked ? 'On a locked layer' : '';
    row.why.hidden = !row.why.textContent;
  });
  if (chosen !== markedRow) {
    markedRow = chosen;
    if (chosen) revealRow(numberRows.get(chosen));
  }
}

// ---------------------------------------------------------------- layers panel

let renaming = null;

function moveLayer(id, to) {
  const p = page();
  const from = p.layers.findIndex((l) => l.id === id);
  if (from < 0 || to < 0 || to >= p.layers.length || to === from) return;
  change(() => p.layers.splice(to, 0, ...p.layers.splice(from, 1)));
}

async function deleteLayer(l) {
  const p = page();
  if (p.layers.length < 2) {
    toast('A page needs at least one layer.');
    return;
  }
  if ((l.image || l.objects.length) && !(await confirmed(`Delete the layer "${l.name}" and what is on it?`, 'Delete'))) return;
  const index = p.layers.indexOf(l);
  if (page() !== p || index < 0) return;
  change(() => p.layers.splice(index, 1));
  if (ui.layerId === l.id) ui.layerId = p.layers[Math.max(0, index - 1)].id;
  refresh();
}

function layerButton(label, title, action, pressed) {
  const button = document.createElement('button');
  button.textContent = label;
  button.title = title;
  button.setAttribute('aria-label', title);
  if (pressed !== undefined) button.setAttribute('aria-pressed', String(pressed));
  button.addEventListener('click', action);
  return button;
}

function layerName(l) {
  if (renaming !== l.id) {
    const name = layerButton(l.name, `Layer ${l.name}: click to use, double-click to rename`, () => {
      if (ui.layerId === l.id) return;
      finishText();
      ui.layerId = l.id;
      // The rows stay in place: rebuilding them would break the double-click that renames.
      for (const item of $('layers').children) item.classList.toggle('active', item.dataset.id === l.id);
      refreshOpacity();
    });
    name.className = 'name';
    name.addEventListener('click', (event) => {
      if (event.detail !== 2) return;
      renaming = l.id;
      refreshLayers();
    });
    return name;
  }
  const input = document.createElement('input');
  input.type = 'text';
  input.value = l.name;
  input.maxLength = 80;
  input.setAttribute('aria-label', 'Layer name');
  const finish = (keep) => {
    if (renaming !== l.id) return;
    renaming = null;
    const value = input.value.trim();
    if (keep && value && value !== l.name) change(() => { l.name = value; });
    else refreshLayers();
  };
  input.addEventListener('blur', () => finish(true));
  input.addEventListener('keydown', (event) => {
    if (event.key === 'Enter') finish(true);
    if (event.key === 'Escape') finish(false);
  });
  requestAnimationFrame(() => input.select());
  return input;
}

function refreshLayers() {
  const p = page();
  const items = (p ? [...p.layers].reverse() : []).map((l) => {
    const item = document.createElement('li');
    const index = p.layers.indexOf(l);
    item.className = l.id === ui.layerId ? 'active' : '';
    item.dataset.id = l.id;
    item.append(
      layerButton(l.visible ? 'Shown' : 'Hidden', `${l.visible ? 'Hide' : 'Show'} ${l.name}`, () => change(() => { l.visible = !l.visible; }), l.visible),
      layerButton(l.locked ? 'Locked' : 'Lock', `${l.locked ? 'Unlock' : 'Lock'} ${l.name}`, () => change(() => { l.locked = !l.locked; }), l.locked),
      layerName(l),
      layerButton('\u2191', `Move ${l.name} up`, () => moveLayer(l.id, index + 1)),
      layerButton('\u2193', `Move ${l.name} down`, () => moveLayer(l.id, index - 1)),
      layerButton('\u00d7', `Delete ${l.name}`, () => deleteLayer(l)),
    );
    return item;
  });
  $('layers').replaceChildren(...items);
  $('btn-layer-add').disabled = !p;
  refreshOpacity();
}

function refreshOpacity() {
  const l = layer();
  $('opacity').disabled = !l;
  $('opacity').value = l ? Math.round(l.opacity * 100) : 100;
  $('opacity-value').textContent = `${$('opacity').value}%`;
}

// The list shows the top layer first, so a place in it counts from the other end.
sortable($('layers'), $('panel'), false, (id, to) => moveLayer(id, page().layers.length - 1 - to));

$('btn-layer-add').addEventListener('click', () => {
  const p = page();
  if (!p) return;
  finishText();
  const added = newLayer(`Layer ${p.layers.length + 1}`);
  change(() => p.layers.splice(p.layers.findIndex((l) => l.id === ui.layerId) + 1, 0, added));
  ui.layerId = added.id;
  refresh();
});

$('opacity').addEventListener('input', () => {
  const l = layer();
  if (!l) return;
  const value = Number($('opacity').value) / 100;
  change(() => { l.opacity = value; }, 'opacity' + l.id);
});

// ---------------------------------------------------------------- refresh

function refresh() {
  for (const button of document.querySelectorAll('.tool')) {
    button.setAttribute('aria-pressed', String(button.dataset.tool === ui.tool));
  }
  $('btn-undo').disabled = !undoStack.length;
  $('btn-redo').disabled = !redoStack.length;
  $('btn-copy').disabled = $('btn-export').disabled = !page();
  refreshOptions();
  refreshPages();
  refreshCaptures();
  refreshLayers();
  refreshNumbers();
  requestRender();
}

// ---------------------------------------------------------------- server

async function api(path, options = {}) {
  const response = await fetch(path, { cache: 'no-store', signal: AbortSignal.timeout(60000), ...options });
  let body = null;
  try {
    body = await response.json();
  } catch {
    // Handled below.
  }
  if (!response.ok || body === null) {
    const error = new Error((body && body.error) || `The server answered ${response.status}.`);
    error.status = response.status;
    throw error;
  }
  return body;
}

const sendJson = (path, method, data) => api(path, { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data) });

async function uploadBlob(sketchId, blob) {
  const answer = await api(`/api/sketches/${sketchId}/images`, { method: 'POST', headers: { 'Content-Type': blob.type }, body: blob });
  return answer.image;
}

// ---------------------------------------------------------------- saving

let changeSeq = 0;
let savedSeq = 0;
let saving = null;
let saveTimer = null;
let retryDelay = 0;
let saveError = '';
let conflict = false;
let lastSaved = '';

const dirty = () => changeSeq !== savedSeq;

let toldDirty = false; // what the window was last told, for when Windows signs out

function tellDirty() {
  const unsaved = dirty() || Boolean(conflict) || Boolean(textEdit); // a text box holds what is typed
  if (unsaved === toldDirty || !(bridge() && bridge().page_dirty)) return;
  toldDirty = unsaved;
  bridge().page_dirty(bridgeToken(), unsaved);
}

function showSaveState() {
  tellDirty();
  const state = $('save-state');
  let text = doc.revision ? 'Saved' : 'New';
  if (saving && !saveError) text = 'Saving';
  else if (conflict) text = 'Not saved';
  else if (saveError) text = 'Not saved, retrying';
  else if (dirty()) text = 'Not saved';
  state.textContent = text;
  state.title = saveError;
  state.classList.toggle('bad', conflict || Boolean(saveError));
}

function scheduleSave(delay) {
  clearTimeout(saveTimer);
  if (!conflict) saveTimer = setTimeout(() => flush().catch(() => {}), delay);
}

function markDirty() {
  changeSeq += 1;
  // The first change to a read-only sketch offers a copy, and every later one still does.
  if (conflict || doc.readonly) showConflict(conflict || 'readonly');
  scheduleSave(800);
  showSaveState();
}

// JSON with sorted keys, to compare documents whatever order the server wrote them in.
function stable(value) {
  return JSON.stringify(value, (key, v) => (v && typeof v === 'object' && !Array.isArray(v)
    ? Object.fromEntries(Object.keys(v).sort().map((k) => [k, v[k]])) : v));
}

const contentOf = (sketch) => stable({ title: sketch.title, notes: sketch.notes, pages: sketch.pages });

// The pages with each picture under the name this sketch knows it by.
function namedPages(pages, sketchId) {
  const name = (key) => (key && images.get(key) && images.get(key).remote[sketchId]) || key;
  return pages.map((p) => ({
    ...p,
    layers: p.layers.map((l) => ({
      ...l,
      image: name(l.image),
      objects: l.objects.map((o) => (o.type === 'image' ? { ...o, image: name(o.image) } : o)),
    })),
  }));
}

// Puts every picture the pages use on the server for this sketch, once each.
async function uploadImages(sketchId, pages) {
  for (const key of imageKeys(pages)) {
    const entry = images.get(key);
    if (!entry || (entry.remote[sketchId] && !entry.missing.has(sketchId))) continue;
    if (!entry.blob) {
      const response = await fetch(entry.url);
      if (!response.ok) throw new Error('A picture could not be read back to save it.');
      entry.blob = await response.blob();
    }
    entry.remote[sketchId] = await uploadBlob(sketchId, entry.blob);
    entry.missing.delete(sketchId);
  }
}

// After a save that kept no copies: what the file does not hold is no longer on the server, and is
// sent again if undo brings it back.
function forgetPictures(sketchId, pages) {
  const held = imageKeys(pages);
  for (const entry of images.values()) {
    const name = entry.remote[sketchId];
    if (name && !held.has(name)) entry.missing.add(sketchId);
  }
}

// The file name is the title, which may differ from what was typed.
function showTitle() {
  doc.title = doc.named;
  $('title').value = doc.title;
}

const renamedOutside = (name) => toast(`The file was renamed, so this sketch is now "${name}".`);

const CONFLICTS = {
  changed: 'This sketch was changed somewhere else, so yours is not saved.',
  gone: "This sketch's file was moved, deleted or replaced, so yours is not saved.",
  readonly: 'This sketch cannot be written where it is, so your changes are not saved. Save a copy in Sketches.',
};

// Said with a save that did not happen, where the file still holds what was hidden here.
const unsavedHide = () => ((doc.hidSeq || 0) > savedSeq ? STILL_IN_FILE : '');

function showConflict(kind) {
  conflict = kind;
  clearTimeout(saveTimer);
  $('banner-text').textContent = CONFLICTS[kind] + unsavedHide();
  $('btn-load-newer').hidden = kind !== 'changed';
  $('banner').hidden = false;
  showSaveState();
}

// A save that failed, and is being tried again: a copy can be saved meanwhile.
function showFailed(message) {
  $('banner-text').textContent = `Not saved: ${message} It is being tried again.${unsavedHide()}`;
  $('btn-load-newer').hidden = true;
  $('banner').hidden = false;
}

// The same file path, or the same file under another name (server: _same_place).
function samePlace(one, other) {
  const [path, identity] = one.split('/');
  const [path2, identity2] = other.split('/');
  return path === path2 || (Boolean(identity) && identity === identity2);
}

async function saveOnce() {
  const target = doc;
  const seq = changeSeq;
  const pages = copyPages(target.pages);
  const typed = target.title;
  const title = typed.trim() || UNTITLED;
  const notes = target.notes;
  // A new sketch makes no file until it has a page or a note.
  if (!target.revision && !pages.length && !notes.trim()) {
    savedSeq = seq;
    return;
  }
  if (!target.id) target.id = (await sendJson('/api/sketches', 'POST', {})).id;
  await uploadImages(target.id, pages);
  const content = { title, named: target.named, notes, pages: namedPages(pages, target.id) };
  // Not while a send has pictures on their way.
  const scrub = Boolean(target.scrub) && !send.uploading;
  const put = () => sendJson(`/api/sketches/${target.id}`, 'PUT', { ...content, revision: target.revision, stamp: target.stamp, at: target.at, scrub });
  let answer;
  try {
    try {
      answer = await put();
    } catch (error) {
      if (error.status !== 409) throw error;
      // Not a real conflict if the server holds what was last saved here, or what is being sent
      // now (an answer that got lost).
      const server = await api(`/api/sketches/${target.id}`);
      const held = contentOf(server);
      if (held !== lastSaved && held !== contentOf(content)) {
        if (doc === target) conflict = 'changed';
        throw error;
      }
      Object.assign(target, { revision: server.revision, stamp: server.stamp, at: server.at });
      answer = await put();
    }
  } catch (error) {
    if (doc === target && (error.status === 410 || (error.status === 404 && target.revision))) conflict = 'gone';
    throw error;
  }
  const ours = title !== target.named; // the title was changed here
  Object.assign(target, { revision: answer.revision, stamp: answer.stamp, at: answer.at || null, named: answer.title });
  if (doc !== target) return;
  if (scrub) forgetPictures(target.id, content.pages);
  lastSaved = contentOf({ ...content, title: answer.title });
  savedSeq = seq;
  window.history.replaceState(null, '', `/?sketch=${target.id}`);
  if (!ours && answer.title !== title) renamedOutside(answer.title);
  // Not while the title is being typed, unless the file was renamed outside.
  if (target.title === typed && (!ours || document.activeElement !== $('title'))) showTitle();
  refreshPages();
}

// Whether the file is still as it was, asked when the window is looked at again.
async function checkFile() {
  const target = doc;
  const { revision, stamp } = target;
  if (!revision || saving || send.busy || conflict === 'changed') return;
  const same = () => doc === target && !saving && !send.busy && target.revision === revision && target.stamp === stamp;
  try {
    const found = await api(`/api/sketches/${target.id}/state`);
    if (!same()) return;
    if (target.at && !samePlace(target.at, found.at)) {
      showConflict('gone'); // another file, such as a copy, is what has the ID now
      return;
    }
    target.at = found.at;
    if (found.stamp !== stamp) {
      showConflict('changed');
      return;
    }
    if (conflict === 'gone') { // it is back
      conflict = false;
      saveError = '';
      $('banner').hidden = true;
      if (dirty()) scheduleSave(0);
      showSaveState();
    }
    if (found.title !== target.named) {
      const untouched = target.title === target.named;
      target.named = found.title;
      lastSaved = stable({ ...JSON.parse(lastSaved), title: found.title });
      if (untouched) showTitle();
      renamedOutside(found.title);
    }
  } catch (error) {
    if (same() && error.status === 410) showConflict('gone');
  }
}
window.addEventListener('focus', checkFile);

// Saves until everything changed before the call is on the server.
async function flush() {
  const target = doc;
  const goal = changeSeq;
  while (doc === target && savedSeq < goal) {
    if (saving) {
      await saving.catch(() => {});
      continue;
    }
    if (conflict) throw new Error(CONFLICTS[conflict]);
    saving = saveOnce();
    showSaveState();
    try {
      await saving;
      retryDelay = 0;
      saveError = '';
      if (!conflict) $('banner').hidden = true;
    } catch (error) {
      if (doc !== target) return;
      saveError = error.message;
      if (conflict) {
        showConflict(conflict);
      } else {
        if (!retryDelay) toast(`Not saved: ${error.message} Trying again.`);
        retryDelay = Math.min(retryDelay ? retryDelay * 2 : 1000, 15000);
        scheduleSave(retryDelay);
        showFailed(error.message);
      }
      throw error;
    } finally {
      saving = null;
      showSaveState();
    }
  }
}

function setDoc(next) {
  finishText();
  endDrag();
  clearTimeout(saveTimer);
  if (doc.scrub) letGo(next.pages); // closing the sketch makes what was hidden final
  doc = next;
  changeSeq = savedSeq = 0;
  retryDelay = 0;
  saveError = '';
  conflict = false;
  renaming = null;
  undoStack.length = 0;
  redoStack.length = 0;
  layerCache.clear();
  views.clear();
  cards.clear();
  $('pages').replaceChildren();
  send.choice = null;
  send.picked = null;
  if (send.follow && send.follow.sketch !== doc.id) send.follow = null;
  send.states = {};
  send.last = null;
  $('banner').hidden = true;
  $('repaired').hidden = !doc.repaired;
  $('repaired-text').textContent = doc.repaired || '';
  $('send-result').textContent = '';
  $('paste-box').hidden = true;
  $('title').value = doc.title;
  $('notes').value = doc.notes;
  window.history.replaceState(null, '', doc.id ? `/?sketch=${doc.id}` : '/');
  ui.pageId = null;
  showPage(doc.pages.length ? doc.pages[0].id : null);
  showSaveState();
  refreshAsk();
  refreshSend();
  pollClaude();
}

// Lets go of every picture the next sketch does not use, and of the copied area.
function letGo(pages) {
  const held = imageKeys(pages);
  for (const [key, entry] of images) {
    if (held.has(key)) continue;
    if (entry.url.startsWith('blob:')) URL.revokeObjectURL(entry.url);
    images.delete(key);
  }
  ui.clip = null;
}

async function loadSketch(id) {
  const sketch = await api(`/api/sketches/${encodeURIComponent(id)}`);
  lastSaved = contentOf(sketch);
  const pages = sketch.pages || [];
  // The window holds the pictures itself, so it can save them even if the file goes away.
  await Promise.all([...imageKeys(pages)].map(async (key) => {
    let entry = images.get(key);
    if (!entry) {
      const url = `/api/sketches/${sketch.id}/images/${key}`;
      const response = await fetch(url);
      const blob = response.ok ? await response.blob() : null;
      entry = images.get(key) || addImage(key, blob ? URL.createObjectURL(blob) : url, blob);
    }
    entry.remote[sketch.id] = key;
    entry.missing.delete(sketch.id);
  }));
  setDoc({ id: sketch.id, title: sketch.title, named: sketch.title, stamp: sketch.stamp, at: sketch.at, readonly: sketch.readonly, repaired: sketch.repaired, revision: sketch.revision, notes: sketch.notes || '', ask: sketch.ask || null, captures: sketch.captures || [], pages });
}

// Saves before leaving the current sketch; if that fails, asks before dropping the changes.
async function leaveSketch() {
  finishText();
  try {
    do {
      await flush();
    } while (dirty());
    return true;
  } catch (error) {
    return confirmed(`This sketch is not saved (${error.message}). Leave it and lose the changes?`, 'Lose changes');
  }
}

// The window program (app.py) calls these two, and keeps its window open if they fail.
async function appSave() {
  finishText();
  endDrag();
  await takeCaptured(); // a picture from the shortcut belongs to this sketch
  // A send marks its pages when it ends, so leaving before then would lose the marks.
  const limit = Date.now() + 15000;
  do {
    while (send.busy) {
      if (Date.now() > limit) throw new Error('A send is still running.');
      await new Promise((resolve) => setTimeout(resolve, 100));
    }
    await flush();
  } while (dirty() || send.busy);
}

async function appOpen(id) {
  await appSave();
  for (const dialog of document.querySelectorAll('dialog[open]')) dialog.close();
  if (id !== doc.id) await loadSketch(id);
}

// ---- for the window, when it stays by the clock

// Pictures taken with the shortcut become pages of whatever sketch is open when each is ready.
// One run at a time, and each goes on until none waits, so that none is left or lost.
let taking = Promise.resolve();

function takeCaptured() {
  const run = taking.then(addCaptured);
  taking = run.catch(() => {});
  return run;
}

async function addCaptured() {
  if (!(bridge() && bridge().capture_pending)) return;
  for (;;) {
    const { pictures } = await bridge().capture_pending(bridgeToken());
    if (!pictures || !pictures.length) return;
    for (const picture of pictures) {
      try {
        const blob = await (await fetch(`data:image/png;base64,${picture.image}`)).blob();
        const entry = await addBlob(blob);
        let { name } = picture;
        if (picture.numbered) { // a window: its program and the first number no page has
          let n = 1;
          while (doc.pages.some((p) => p.name === `${picture.name} ${n}`)) n += 1;
          name = `${picture.name} ${n}`;
        }
        addPages([makePage(name, entry.img.naturalWidth, entry.img.naturalHeight, entry.key)]);
        setTool('pin');
      } catch (error) {
        captureFailed(`A capture could not be added: ${error.message}`);
      }
    }
  }
}

const pause = () => new Promise((resolve) => setTimeout(resolve, 200));

// Said in a box that stays until it is read, once no other is open.
let saying = Promise.resolve();

function captureFailed(why) {
  saying = saying.then(async () => {
    while (document.querySelector('dialog[open]')) await pause();
    await question(why, [['OK', true]]);
  });
}

// Called by the window. With a dialog open, or a send running, the picture waits.
async function appCaptured() {
  try {
    while (document.querySelector('dialog[open]') || send.busy) await pause();
    finishText();
    endDrag();
    await takeCaptured();
  } catch (error) {
    captureFailed(`A capture could not be added: ${error.message}`);
  }
}

// Closing to the clock makes what was hidden final, as closing did.
function appToClock() {
  if (!doc.scrub) return;
  undoStack.length = redoStack.length = 0;
  layerCache.clear();
  letGo(doc.pages);
  refresh();
  refreshPages();
}

// The window is back from the clock: catch up at once.
function appShown() {
  pollClaude();
  checkFile();
  render();
}

$('btn-load-newer').addEventListener('click', async () => {
  try {
    await loadSketch(doc.id);
  } catch (error) {
    toast(error.message);
  }
});

const base64Of = async (entry) => {
  const blob = entry.blob || await (await fetch(entry.url)).blob();
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result.slice(reader.result.indexOf(',') + 1));
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(blob);
  });
};

// For when Sketches takes nothing, such as on a full disk: a copy wherever the person chooses. Only
// the program's own window can. The pictures go along, as nothing may be written for them either.
async function saveElsewhere(target, title) {
  if (!(bridge() && bridge().save_copy)) return;
  try {
    finishText();
    const goal = changeSeq;
    const pages = copyPages(target.pages);
    const pictures = {};
    for (const key of imageKeys(pages)) pictures[key] = await base64Of(images.get(key));
    const found = await bridge().save_copy(bridgeToken(), { title, notes: target.notes, pages }, pictures);
    if (found.error) await question(found.error, [['OK', true]]);
    else if (found.file && doc === target) {
      savedSeq = goal; // the work is safe, so the window may be closed
      saveError = '';
      $('banner-text').textContent = `A copy of your work is saved as ${found.file}`;
      $('banner').hidden = false;
      showSaveState();
    }
  } catch (error) {
    toast(error.message);
  }
}

$('btn-save-copy').addEventListener('click', async () => {
  const target = doc;
  $('btn-save-copy').disabled = true;
  try {
    while (saving) await saving.catch(() => {});
    if (doc !== target) return;
    finishText();
    clearTimeout(saveTimer);
    const before = {};
    for (const key of ['id', 'revision', 'stamp', 'at', 'named', 'title', 'ask', 'captures', 'readonly']) before[key] = target[key];
    const was = conflict;
    const title = `${target.title.trim() || UNTITLED} (copy)`;
    const show = () => {
      $('title').value = target.title;
      refreshAsk();
      refreshCaptures();
    };
    // A new file, made by the save, which uploads the pictures again.
    Object.assign(target, { id: null, revision: 0, stamp: null, at: null, named: null, title, ask: null, captures: [], readonly: null });
    conflict = false;
    saveError = '';
    $('banner').hidden = true;
    show();
    markDirty();
    try {
      await flush();
    } catch (error) {
      if (doc !== target) return;
      // The copy was not made: back to the sketch as it was, which is still not saved.
      clearTimeout(saveTimer);
      Object.assign(target, before);
      show();
      conflict = was;
      saveError = error.message;
      if (was) showConflict(was);
      else showFailed(error.message);
      await saveElsewhere(target, title);
      if (!was && doc === target && dirty()) scheduleSave(retryDelay || 1000);
    }
  } finally {
    $('btn-save-copy').disabled = false;
  }
});

window.addEventListener('beforeunload', (event) => {
  finishText();
  if (!dirty() && !send.busy) return;
  flush().catch(() => {});
  event.preventDefault();
  event.returnValue = '';
});

$('title').addEventListener('input', () => {
  doc.title = $('title').value;
  markDirty();
});
$('title').addEventListener('blur', async () => {
  const target = doc;
  await flush().catch(() => {});
  if (doc === target && target.named && !dirty() && document.activeElement !== $('title')) showTitle();
});
$('notes').addEventListener('input', () => {
  doc.notes = $('notes').value;
  markDirty();
});

// ---------------------------------------------------------------- opening sketches

// The Open window of Windows, which only the program's own window can show.
$('btn-open').addEventListener('click', async () => {
  finishText();
  $('btn-open').disabled = true;
  try {
    const found = await bridge().open_sketch(bridgeToken());
    if (found.error) await question(found.error, [['OK', true]]);
    else if (found.id && await leaveSketch()) await loadSketch(found.id);
  } catch (error) {
    toast(error.message);
  } finally {
    $('btn-open').disabled = send.busy;
  }
});
$('btn-new').addEventListener('click', async () => {
  if (await leaveSketch()) setDoc(blankDoc());
});

// ---------------------------------------------------------------- adding a scene

function openAdd() {
  finishText();
  $('dlg-add').showModal();
  $('btn-file').focus();
}

// ---------------------------------------------------------------- the window's bridge

// What only the program's own window can do (app.py). A plain browser has none of it.
const bridge = () => (window.pywebview && window.pywebview.api) || null;
// What shows the window that a call comes from the page it serves.
const bridgeToken = () => document.querySelector('meta[name="asc-token"]').content;

// ---------------------------------------------------------------- capture

const CAPTURE_HINTS = {
  window: 'Pick a window. Menus that are open are not part of it: use Screen or Area for those.',
  screen: 'Pick a screen. This window gets out of the way first.',
  area: 'Pick a screen to freeze, then drag a rectangle on it.',
};
const capture = { kind: 'window', request: null, run: 0, found: null, busy: false, shot: null, name: '', rect: null };

const canCapture = () => Boolean(bridge() && bridge().capture_take);

// The AI's requests for captures, above the canvas, each marked once a page answers it.
function refreshCaptures() {
  const asked = doc.captures || [];
  const signature = JSON.stringify([canCapture(), asked.map((c) => [c.id, c.text, doc.pages.some((p) => p.capture === c.id)])]);
  const box = $('captures');
  box.hidden = !asked.length;
  if (box.dataset.signature === signature) return;
  box.dataset.signature = signature;
  box.replaceChildren(...asked.map((request) => {
    const row = element('div', 'capture-ask');
    const text = element('span');
    const added = doc.pages.some((p) => p.capture === request.id);
    text.textContent = `Your AI asks for a capture: ${request.text}${added ? ' (added)' : ''}`;
    row.append(text);
    if (canCapture()) {
      const button = element('button', added ? '' : 'primary');
      button.textContent = 'Capture';
      button.addEventListener('click', () => openCapture(request));
      row.append(button);
    }
    return row;
  }));
}

function showBridgeButtons() {
  $('btn-capture').hidden = $('btn-add-capture').hidden = !canCapture();
  $('btn-open').hidden = !(bridge() && bridge().open_sketch);
  refreshCaptures();
  readClaude();
  pollClaude(); // at once, not at the next round
  checkShortcut();
  appCaptured(); // one taken while the page was loading
}

function showArea(shown) {
  $('capture-choose').hidden = shown;
  $('capture-area').hidden = !shown;
  $('btn-capture-use').hidden = !shown;
  $('btn-capture-use').disabled = true;
  $('dlg-capture').classList.toggle('wide', shown);
}

function refreshCaptureList() {
  for (const button of document.querySelectorAll('[data-capture]')) button.setAttribute('aria-pressed', String(button.dataset.capture === capture.kind));
  $('capture-hint').textContent = CAPTURE_HINTS[capture.kind];
  const row = (label, detail, which, preview) => {
    const button = element('button');
    if (preview !== undefined) {
      const picture = element(preview ? 'img' : 'span', preview ? '' : 'no-preview');
      if (preview) {
        picture.src = `data:image/png;base64,${preview}`;
        picture.alt = '';
      }
      button.append(picture);
    }
    const text = element('span');
    const small = element('small');
    text.textContent = label;
    small.textContent = detail;
    text.append(small);
    button.append(text);
    button.disabled = capture.busy;
    button.addEventListener('click', () => takeCapture(which));
    return button;
  };
  const found = capture.found;
  let rows = [];
  if (found && capture.kind === 'window') rows = found.windows.map((w) => row(w.title, w.program, w.id, w.preview));
  else if (found) {
    rows = found.screens.map((m, i) => row(`Screen ${i + 1}`, `${m.width} x ${m.height}${m.primary ? ', main' : ''}`, i));
    if (capture.kind === 'screen' && rows.length > 1) rows.push(row('All screens', 'One picture of every screen', 'all'));
  }
  $('capture-list').replaceChildren(...rows);
  if (!rows.length) $('capture-list').textContent = found ? 'There is no window to capture.' : 'Looking';
}

async function loadCaptureList() {
  const run = capture.run;
  const found = await bridge().capture_list(bridgeToken());
  if (run !== capture.run) return;
  if (found.error) $('capture-error').textContent = found.error;
  capture.found = found.error ? { windows: [], screens: [] } : found;
  refreshCaptureList();
}

// `request` is the AI's, when its button was used.
async function openCapture(request) {
  if (!canCapture() || $('dlg-capture').open) return;
  finishText();
  if ($('dlg-add').open) $('dlg-add').close();
  Object.assign(capture, { request: request ? request.id : null, found: null, busy: false });
  $('capture-for').hidden = !request;
  $('capture-for').textContent = request ? `Your AI asks for a capture: ${request.text}` : '';
  $('capture-error').textContent = '';
  showArea(false);
  refreshCaptureList();
  $('dlg-capture').showModal();
  await loadCaptureList();
}

async function takeCapture(which) {
  if (capture.busy) return;
  capture.busy = true;
  const run = capture.run;
  const target = doc;
  $('capture-error').textContent = '';
  refreshCaptureList();
  try {
    const answer = await bridge().capture_take(bridgeToken(), capture.kind, which, Number($('capture-delay').value));
    if (run !== capture.run || doc !== target) return;
    if (answer.error) {
      $('capture-error').textContent = answer.error;
      return;
    }
    const blob = await (await fetch(`data:image/png;base64,${answer.image}`)).blob();
    if (capture.kind !== 'area') {
      await addCapture(blob, answer.name, answer.numbered);
      return;
    }
    capture.shot = await createImageBitmap(blob);
    capture.name = answer.name;
    capture.rect = null;
    showArea(true);
    $('capture-canvas').width = capture.shot.width;
    $('capture-canvas').height = capture.shot.height;
    drawArea();
  } catch (error) {
    $('capture-error').textContent = error.message;
  } finally {
    if (run === capture.run) {
      capture.busy = false;
      refreshCaptureList();
    }
  }
}

async function addCapture(blob, name, numbered) {
  const { request } = capture;
  $('dlg-capture').close();
  let label = name;
  if (numbered) { // a window: its program and the first number no page has
    let n = 1;
    while (doc.pages.some((p) => p.name === `${name} ${n}`)) n += 1;
    label = `${name} ${n}`;
  }
  await addPictures([blob], [label], { request });
}

function drawArea() {
  const canvas = $('capture-canvas');
  const ctx = canvas.getContext('2d');
  ctx.drawImage(capture.shot, 0, 0);
  const r = capture.rect;
  $('btn-capture-use').disabled = !r || r.w < 1 || r.h < 1;
  if (!r) return;
  ctx.fillStyle = '#0008';
  ctx.beginPath();
  ctx.rect(0, 0, canvas.width, canvas.height);
  ctx.rect(r.x, r.y, r.w, r.h);
  ctx.fill('evenodd');
  ctx.strokeStyle = '#fff';
  ctx.lineWidth = Math.max(1, canvas.width / canvas.clientWidth);
  ctx.strokeRect(r.x, r.y, r.w, r.h);
}

// The rectangle, in the frozen picture's own pixels.
dragArea($('capture-canvas'), (x, y, event) => {
  const to = { x: Math.round(x * capture.shot.width), y: Math.round(y * capture.shot.height) };
  if (event.type === 'pointerdown') capture.from = to;
  const { from } = capture;
  capture.rect = { x: Math.min(from.x, to.x), y: Math.min(from.y, to.y), w: Math.abs(to.x - from.x), h: Math.abs(to.y - from.y) };
  drawArea();
});
$('btn-capture-use').addEventListener('click', async () => addCapture(await canvasBlob(cropCanvas(capture.shot, capture.rect)), capture.name));
$('btn-capture').addEventListener('click', () => openCapture());
$('btn-add-capture').addEventListener('click', () => openCapture());
$('btn-capture-cancel').addEventListener('click', () => $('dlg-capture').close());
// The frozen picture and the list are let go of with the dialog.
$('dlg-capture').addEventListener('close', () => {
  capture.run += 1;
  capture.found = null;
  capture.shot = null;
  $('capture-list').replaceChildren();
  $('capture-canvas').width = 0;
});
for (const button of document.querySelectorAll('[data-capture]')) {
  button.addEventListener('click', () => {
    capture.kind = button.dataset.capture;
    $('capture-error').textContent = '';
    refreshCaptureList();
  });
}
window.addEventListener('pywebviewready', showBridgeButtons);

$('btn-add').addEventListener('click', openAdd);
$('empty-add').addEventListener('click', openAdd);
$('empty-blank').addEventListener('click', addBlankPage);
$('btn-add-cancel').addEventListener('click', () => $('dlg-add').close());
$('btn-blank').addEventListener('click', () => {
  $('dlg-add').close();
  addBlankPage();
});
$('btn-file').addEventListener('click', () => $('file-input').click());
$('file-input').addEventListener('change', () => {
  const files = [...$('file-input').files];
  $('file-input').value = '';
  $('dlg-add').close();
  addPictures(files, files.map((f) => f.name));
});

const isTextField = (element) => Boolean(element && element.closest
  && element.closest('textarea, [contenteditable], input:not([type=range]):not([type=radio]):not([type=checkbox])'));

document.addEventListener('paste', async (event) => {
  const open = document.querySelector('dialog[open]');
  if (open && open !== $('dlg-add')) return;
  const item = [...event.clipboardData.items].find((i) => i.kind === 'file' && i.type.startsWith('image/'));
  if (isTextField(event.target) && (!item || event.clipboardData.types.includes('text/plain'))) return;
  // An area copied here still pastes if the browser refused it to the clipboard.
  if (!item && !(ui.clip && page() && !open)) return;
  event.preventDefault();
  let blob = item && item.getAsFile();
  if (open) open.close();
  finishText();
  if (drag) return;
  if (!page()) {
    addPictures([blob], []);
    return;
  }
  if (!blob) blob = await canvasBlob(ui.clip.canvas);
  const bitmap = await createImageBitmap(blob);
  const own = ui.clip && bitmap.width === ui.clip.w && bitmap.height === ui.clip.h ? ui.clip : null;
  if (own || ui.tool === 'area') {
    pasteIntoLayer(blob, own || ui.area).catch((error) => toast(error.message));
    return;
  }
  const choice = await question('Paste the picture where?', [['Into the current layer', 'layer'], ['New page', 'page']]);
  if (choice === 'page') addPictures([blob], []);
  else if (choice === 'layer') pasteIntoLayer(blob).catch((error) => toast(error.message));
});

// A link or text dropped anywhere else would take the window to it: only text fields keep the drop.
const takesText = (target) => {
  const at = target instanceof Element ? target : target.parentElement;
  return Boolean(at && at.closest('textarea, input:not([type]), input[type="text"]'));
};
window.addEventListener('dragover', (event) => {
  const files = event.dataTransfer.types.includes('Files');
  if (!files && takesText(event.target)) return;
  event.preventDefault();
  if (!files) event.dataTransfer.dropEffect = 'none';
});
window.addEventListener('drop', (event) => {
  if (!event.dataTransfer.types.includes('Files')) {
    if (!takesText(event.target)) event.preventDefault();
    return;
  }
  event.preventDefault();
  const open = document.querySelector('dialog[open]');
  if (open && open !== $('dlg-add')) return;
  const files = [...event.dataTransfer.files].filter((f) => f.type.startsWith('image/'));
  if (files.length) {
    if (open) open.close();
    addPictures(files, files.map((f) => f.name));
  } else toast('Only pictures can be dropped here.');
});

// ---------------------------------------------------------------- copy and export

// Must be called straight from the click or key press, so the clipboard accepts it.
function copyPicture() {
  finishText();
  const p = page();
  if (p) copyCanvas(flatten(p, ui.area), ui.area ? 'area' : 'page');
}

function copyCanvas(source, what) {
  const blob = canvasBlob(source);
  const refused = async (error) => {
    try {
      const picture = $('picture-img');
      if (picture.src) URL.revokeObjectURL(picture.src);
      picture.src = URL.createObjectURL(await blob);
      $('picture-why').textContent = `The browser would not put the picture on the clipboard (${error.message}). Right-click it and choose "Copy image".`;
      $('dlg-picture').showModal();
    } catch (failure) {
      toast(failure.message);
    }
  };
  try {
    navigator.clipboard.write([new ClipboardItem({ 'image/png': blob })]).then(() => toast(`Copied the ${what}.`), refused);
  } catch (error) {
    refused(error);
  }
}

async function exportPicture() {
  finishText();
  const p = page();
  if (!p) return;
  const canvas = flatten(p, ui.area);
  const name = `${p.name.replace(/[\\/:*?"<>|]+/g, '-').trim() || 'sketch'}.png`;
  // A plain download: the desktop program turns it into a normal Save dialog.
  const link = document.createElement('a');
  link.href = URL.createObjectURL(await canvasBlob(canvas));
  link.download = name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 10000);
}

$('btn-copy').addEventListener('click', copyPicture);
$('btn-export').addEventListener('click', () => exportPicture().catch((error) => toast(error.message)));
$('btn-picture-close').addEventListener('click', () => $('dlg-picture').close());

// ---------------------------------------------------------------- send panel and your AI's question

// `picked` is a choice made by hand since this sketch was opened; it is also remembered for the next.
const send = { choice: null, picked: null, listeners: [], claude: [], line: [], moved: {}, start: { offered: false, program: false, connected: false, unjoined: false, projects: [] }, project: readStored('project', ''), auto: readStored('startAuto', true), remote: readStored('startRemote', true), follow: null, followed: '', startedAt: -Infinity, polled: false, looking: Boolean(bridgeToken()), states: {}, last: null, busy: false };
// Claude sessions are listed and sent to only through the window, never by the page's server.
const hasClaude = () => Boolean(bridge() && bridge().claude_poll);

async function askClaude(name, ...args) {
  const found = await bridge()[name](bridgeToken(), ...args);
  if (found.error) throw new Error(found.error);
  return found;
}

// Sessions that can take this sketch, those waiting for it in particular first.
const eligible = () => send.listeners.filter((l) => !l.sketch || l.sketch === doc.id)
  .sort((a, b) => Number(b.sketch === doc.id) - Number(a.sketch === doc.id));

function claudeLabel(c) {
  const more = [c.folder !== c.name && c.folder, c.state].filter(Boolean).join(', ');
  const label = more ? `${c.name} (${more})` : c.name;
  return c.joined ? label : `${label}: joins after its next reply`;
}

// The chosen folder of a new Claude session, if it is one that is listed.
const project = () => send.start.projects.find((p) => p.path === send.project);

// A new Claude session can be started, or its link opened; and it starts by itself.
const canStart = () => Boolean(send.start.offered || send.start.program);
const startsItself = () => Boolean(send.start.program && send.auto);
const AGAIN_MS = 1500; // after a new session's send, before another may be made
const FOLLOW_MS = 5 * 60 * 1000; // a session that joins later than this no longer takes "Send to"
// A new session as the default: where its link opens, as in 2.2, or it starts by itself and a
// project is set, so that Send is not off from the beginning.
const defaultNew = () => (send.start.offered || (send.start.program && project()) ? 'start' : 'paste');

// The "Send to" list, in order: sessions that wait for this very sketch, Claude sessions, other
// sessions that run `wait`, a new Claude session where it can be started, and a new session by a
// line to paste.
function sendOptions() {
  // In the window, until the bridge has said which sessions there are.
  if (send.looking) return [{ key: '', name: '', label: 'Looking for sessions...', off: true, looking: true }];
  const wait = (l) => ({ key: `wait:${l.id}`, name: l.label || l.id, label: `${l.label || l.id} (waiting)`, wait: l.id, asked: Boolean(doc.id) && l.sketch === doc.id });
  const waits = eligible().map(wait);
  return [
    ...waits.filter((w) => w.asked),
    ...send.claude.map((c) => ({ key: `claude:${c.id}`, name: c.name, label: claudeLabel(c), session: c.id, off: !c.joined })),
    ...waits.filter((w) => !w.asked),
    ...(canStart() ? [{ key: 'start', name: 'New Claude session', label: 'New Claude session', start: true, off: !project() || project().gone }] : []),
    { key: 'paste', name: 'New session (line to paste)', label: 'New session (line to paste)', paste: true },
  ];
}

// Where a send goes now. A chosen session that is gone stays chosen, as `gone`: nothing else is
// ever picked in its place.
function chosenTo(options = sendOptions()) {
  if (send.looking) return options[0];
  const waiting = options.find((o) => o.wait);
  let want = send.picked || (options[0].asked && options[0]) || readStored('sendTo', null)
    || (doc.ask && waiting) || { key: 'new' };
  // 'new' is a new session by default, and what 2.1 stored: a new Claude session where that can be.
  if (want.key === 'new' || (want.key === 'start' && !canStart())) want = { key: defaultNew() };
  // After /clear the session has a new ID, and the choice goes with it.
  let id = String(want.key).startsWith('claude:') ? want.key.slice(7) : '';
  for (let step = 0; step < 100 && send.moved[id]; step += 1) id = send.moved[id];
  if (id) want = { ...want, key: `claude:${id}` };
  // A wait ends with each send, and the session starts the next under a new ID.
  const found = options.find((o) => o.key === want.key)
    || (String(want.key).startsWith('wait:') && options.find((o) => o.wait && o.name === want.name));
  return found || { key: String(want.key), name: String(want.name), label: `${want.name} (closed)`, gone: true, off: true };
}

function refreshAsk() {
  const ask = doc.ask;
  $('ask').hidden = !ask;
  $('ask-question').textContent = ask ? ask.question : '';
  $('ask-choices').replaceChildren(...((ask && ask.choices) || []).map((choice) => {
    const button = document.createElement('button');
    button.textContent = choice;
    button.setAttribute('aria-pressed', String(send.choice === choice));
    button.addEventListener('click', () => {
      send.choice = send.choice === choice ? null : choice;
      for (const other of $('ask-choices').children) other.setAttribute('aria-pressed', String(other.textContent === send.choice));
    });
    return button;
  }));
}

function refreshSendTo() {
  const options = sendOptions();
  const to = chosenTo(options);
  if (to.gone) options.unshift(to);
  const select = $('send-to');
  const signature = JSON.stringify(options.map((o) => o.key));
  // Rebuilt only when the sessions change, so polling does not close an open list.
  if (select.dataset.signature !== signature) {
    select.dataset.signature = signature;
    select.replaceChildren(...options.map((o) => new Option(o.label, o.key)));
  }
  options.forEach((o, i) => {
    const option = select.options[i];
    if (option.textContent !== o.label) option.textContent = o.label;
    // A new session stays choosable without its project: that is chosen after it.
    option.disabled = Boolean(o.off) && !o.start;
  });
  if (select.value !== to.key) select.value = to.key;
  // Ticked to start itself: nothing else is needed. Else the link needs a program that opens it.
  const noLink = to.start && !startsItself() && !send.start.offered;
  if (noLink) to.off = true;
  let info = '';
  if (to.looking) info = '';
  else if (to.gone) info = send.polled ? `${to.name} has closed. Choose where to send.` : 'Looking for sessions';
  else if (noLink) info = 'No program on this computer opens claude: links. Tick Start automatically.';
  else if (to.start) info = !to.off
    ? (startsItself() ? `Claude starts in a window of its own, minimized.${send.start.connected ? '' : ' Each send starts a new session.'}` : 'The Claude app opens with it filled in. Press Enter there to start.')
    : project() ? 'That folder has gone. Choose another.' : 'Choose a project first.';
  else if (to.off) info = 'This session joins after its next reply.';
  else if (to.paste && !eligible().length) info = 'It is saved, and you get a line to paste into a new session.';
  else if (to.key === send.followed) info = `Send to is now ${to.name}, the session just started.`;
  if ($('send-info').textContent !== info) $('send-info').textContent = info;
  refreshStart(to);
  return to;
}

// The project and name of a new Claude session.
function refreshStart(to) {
  $('start-part').hidden = !to.start;
  if (!to.start) return;
  const { projects } = send.start;
  const select = $('project');
  const label = (p) => {
    const shared = projects.filter((o) => o.name.toLowerCase() === p.name.toLowerCase()).length > 1;
    return `${shared ? `${p.name} (${p.path})` : p.name}${p.gone ? ' (gone)' : ''}`;
  };
  const options = [['', 'Choose a project'], ...projects.map((p) => [p.path, label(p)])];
  const signature = JSON.stringify(options);
  if (select.dataset.signature !== signature) {
    select.dataset.signature = signature;
    select.replaceChildren(...options.map(([value, text]) => {
      const option = new Option(text, value);
      option.title = value;
      return option;
    }));
  }
  const chosen = project() ? send.project : '';
  if (select.value !== chosen) select.value = chosen;
  select.title = chosen;
  const auto = startsItself();
  $('start-auto').checked = auto;
  $('start-auto').disabled = !send.start.program;
  const missing = send.start.program ? '' : 'Needs Claude Code for the terminal. The README says how to get it.';
  if ($('auto-info').textContent !== missing) $('auto-info').textContent = missing;
  $('auto-part').hidden = !auto;
  $('start-remote').checked = Boolean(send.remote);
  // A session that starts by itself is named as it starts. By link, only the connection can name it.
  const named = auto || Boolean(claudeSettings && claudeSettings.connected);
  $('session-name').disabled = !named;
  let note = '';
  if (!named) {
    note = claudeSettings && claudeSettings.blocked ? 'Naming needs the connection to Claude, which this test version does not make here.'
      : !claudeSettings || !(claudeSettings.offered || claudeSettings.old) ? 'Naming needs the connection to Claude, which the installed program makes.'
      : claudeSettings.old ? 'Naming needs the connection brought up to date: press Update Claude connection.'
        : 'Naming needs the connection to Claude: press Connect to Claude.';
  }
  if ($('name-info').textContent !== note) $('name-info').textContent = note;
}

for (const [box, key] of [['start-auto', 'auto'], ['start-remote', 'remote']]) {
  $(box).addEventListener('change', () => {
    send[key] = $(box).checked;
    store(key === 'auto' ? 'startAuto' : 'startRemote', send[key]);
    refreshSend();
  });
}

function chooseProject(path) {
  send.project = path;
  store('project', path);
  refreshSend();
  pollClaude(); // whether it is there
}
$('project').addEventListener('change', () => chooseProject($('project').value));
$('btn-browse').addEventListener('click', async () => {
  try {
    const { folder } = await askClaude('claude_browse');
    if (!folder) return;
    // Listed at once; the next poll says the rest.
    if (!send.start.projects.some((p) => p.path === folder)) {
      send.start.projects = [...send.start.projects, { path: folder, name: folder.split(/[\\/]/).filter(Boolean).pop() || folder, gone: false }];
    }
    chooseProject(folder);
  } catch (error) {
    toast(error.message);
  }
});

// [by the button, under a screenshot and in the list of waiting sends]
const STATES = {
  waiting: ['Waiting for its turn', 'Waiting for its turn'],
  sent: ['Sent', 'Sent'],
  delivered: ['Delivered', 'Delivered'],
  held: ['Waiting in Claude: type anything in that session and it will read it', 'Waiting in Claude'],
  missed: ['Claude has not picked this up. Type anything in that session and it will arrive', 'Not delivered'],
  old: ['It has waited a day, so it is not sent by itself. Press Send again or Cancel', 'Waiting for you'],
  cancelled: ['Cancelled', 'Cancelled'],
  starting: ['Press Enter in the Claude app to start it', 'Press Enter in Claude'],
  started: ['Started', 'Started'],
  // A new session of which the program cannot know, and one it no longer follows.
  opened: ['Opened in the Claude app. Press Enter there if you have not', 'Opened in Claude'],
  lapsed: ['Saved. If no session was started, paste the line into one', 'Saved'],
  // A new session that starts by itself.
  launching: ['Starting\u2026', 'Starting'],
  asking: ['Taking longer than usual. Claude may be asking something in its window', 'Slow to start'],
  window: ['Opened in its own window', 'Opened'],
  ended: ['It ended before it started', 'Not started'],
  closed: ['Its window has closed', 'Window closed'],
};
const isClosed = (id) => send.polled && !send.claude.some((c) => c.id === id);

// How the last send got on, by the button: the one just made, else that of the open page.
function showSendState() {
  if (send.last && send.last.plain) return;
  const p = page();
  const number = send.last ? send.last.number : p && p.sent && p.sent.send;
  const state = send.states[number];
  const kind = state ? state.state : send.last && send.last.start ? send.last.state : 'waiting';
  const link = kind === 'starting' || kind === 'opened'; // may still be started by its link
  const failed = kind === 'ended' || kind === 'closed'; // its window is gone
  const ref = (state && state.start) || (send.last && send.last.start) || '';
  const problem = (link || failed || kind === 'lapsed') && send.last && send.last.problem;
  const show = (id, shown) => {
    $(id).hidden = !shown || !ref || !hasClaude();
    $(id).dataset.start = ref;
  };
  // Also when it has started: it may stand at a permission question in its window.
  show('btn-show-window', kind === 'asking' || kind === 'window' || Boolean(state && state.window));
  show('btn-try-again', failed && send.start.program);
  show('btn-open-again', link || (failed && send.start.offered));
  $('btn-open-again').textContent = failed ? 'Open in the Claude app' : 'Open again';
  // Where nobody can know that it has not started, starting it again asks first.
  const unsure = kind === 'closed' || (kind === 'ended' && !(state ? state.failed : problem));
  $('btn-open-again').dataset.ask = $('btn-try-again').dataset.ask = unsure ? 'yes' : '';
  if (kind === 'opened' && !problem) $('btn-open-again').dataset.ask = 'yes';
  if (!state && !send.last) {
    $('paste-box').hidden = true;
    if ($('send-result').dataset.state) $('send-result').textContent = $('send-result').dataset.state = '';
    return;
  }
  const name = state && send.claude.find((c) => c.id === state.session);
  const what = send.last ? `${send.last.many} (number ${number}) to ${send.last.name}` : `Send ${number}${name ? ` to ${name.name}` : ''}`;
  const gone = state && state.session && !['delivered', 'cancelled', 'started'].includes(state.state) && isClosed(state.session);
  const told = gone ? 'That session has closed. It is kept in line in case it is opened again' : STATES[kind][0];
  const press = ['btn-try-again', 'btn-open-again'].filter((id) => !$(id).hidden).map((id) => $(id).textContent);
  const next = press.length ? `Press ${press.join(' or ')}, or paste the line.` : 'Paste the line into a session.';
  const text = problem ? `${what}: saved. ${problem}. ${next}` : `${what}: ${told}${told.endsWith('\u2026') ? '' : '.'}`;
  if ($('send-result').textContent !== text) $('send-result').textContent = text;
  $('send-result').dataset.state = text;
  const line = (send.last && send.last.paste) || (state && state.paste);
  if (line) $('paste-line').value = line;
  $('paste-box').hidden = !line || !(gone || link || failed || kind === 'lapsed');
}

// A button of a new session's send: asks first where it could start a second one.
function onStartButton(id, name, done) {
  $(id).addEventListener('click', async () => {
    const { start, ask } = $(id).dataset;
    if (ask && !(await confirmed('It may have started already. This could start a second session.', $(id).textContent))) return;
    try {
      await askClaude(name, start);
      done();
    } catch (error) {
      toast(error.message);
    }
    await pollClaude();
    refreshSend();
  });
}
const startedAgain = (state) => () => {
  if (send.last) Object.assign(send.last, { problem: '', state });
};
onStartButton('btn-open-again', 'claude_open', () => {
  startedAgain('opened')();
  toast('Opened in the Claude app.');
});
onStartButton('btn-try-again', 'claude_run', startedAgain('launching'));
onStartButton('btn-show-window', 'claude_show', () => {});

const waitingRows = new Map(); // "sketch send" -> the elements of its row

// Every send that is still in the line, of any sketch, each with a way to take it out.
function showLine() {
  const list = $('line');
  $('line-part').hidden = !send.line.length;
  const wanted = new Set(send.line.map((e) => `${e.sketch} ${e.send}`));
  for (const [key, row] of waitingRows) {
    if (wanted.has(key)) continue;
    row.root.remove();
    waitingRows.delete(key);
  }
  send.line.forEach((entry, i) => {
    const key = `${entry.sketch} ${entry.send}`;
    let row = waitingRows.get(key);
    if (!row) {
      row = { root: document.createElement('li'), text: element('span', ''), again: element('button', ''), cancel: element('button', '') };
      row.again.type = row.cancel.type = 'button';
      row.again.textContent = 'Send again';
      row.cancel.textContent = 'Cancel';
      row.root.append(row.text, row.again, row.cancel);
      row.again.addEventListener('click', () => actOnSend('claude_send_again', entry.sketch, entry.send));
      row.cancel.addEventListener('click', () => actOnSend('claude_cancel', entry.sketch, entry.send));
      waitingRows.set(key, row);
    }
    if (list.children[i] !== row.root) list.insertBefore(row.root, list.children[i] || null);
    const to = send.claude.find((c) => c.id === entry.session);
    const where = to ? to.name : 'a closed session';
    const note = entry.state === 'held' ? ' Cancel only stops following it: Claude keeps its copy.' : '';
    const text = `Send ${entry.send} of ${entry.title} to ${where}: ${STATES[entry.state][0]}.${note}`;
    if (row.text.textContent !== text) row.text.textContent = text;
    row.again.hidden = entry.state !== 'old';
    row.again.setAttribute('aria-label', `Send ${entry.send} of ${entry.title} again`);
    row.cancel.setAttribute('aria-label', `Cancel send ${entry.send} of ${entry.title}`);
  });
}

async function actOnSend(name, sketch, number) {
  try {
    await askClaude(name, sketch, number);
  } catch (error) {
    toast(error.message);
  }
  await pollClaude();
}

function showCardState(card, p) {
  const state = p.sent && send.states[p.sent.send];
  const text = state ? STATES[state.state][1] : '';
  card.state.textContent = text;
  card.state.classList.toggle('missed', Boolean(state) && ['missed', 'held', 'old', 'asking', 'ended'].includes(state.state));
  card.state.title = state ? STATES[state.state][0] : '';
}

function refreshSend() {
  const to = refreshSendTo();
  $('btn-new').disabled = $('btn-open').disabled = $('btn-load-newer').disabled = send.busy;
  const asking = Boolean(doc.ask) && !doc.ask.answered;
  const count = doc.pages.filter(isTicked).length;
  const answerOnly = asking && !count; // a choice or the overall note, with no screenshot
  $('btn-send').disabled = send.busy || !page() || Boolean(to.off);
  $('btn-send').textContent = send.busy ? 'Sending' : asking ? 'Answer with this one' : 'Send this one';
  $('btn-send-ticked').disabled = send.busy || Boolean(to.off) || (!count && !asking);
  $('btn-send-ticked').textContent = answerOnly ? 'Send answer' : `${asking ? 'Answer with' : 'Send'} ticked (${count})`;
  showSendState();
  showLine();
}

// The open Claude sessions, and how far the sends to them got.
async function pollClaude() {
  if (!hasClaude()) return;
  const target = doc;
  let found;
  try {
    found = await askClaude('claude_poll', target.id && target.revision ? target.id : null, send.project || null, send.follow && send.follow.ref);
  } catch {
    return; // the last known states stay
  }
  send.claude = found.sessions;
  send.line = found.line;
  send.moved = found.moved;
  send.start = found.start;
  send.looking = false;
  if (doc === target) send.states = found.sends;
  followNewSession(found.followed);
  for (const p of doc.pages) if (cards.has(p.id)) showCardState(cards.get(p.id), p);
  refreshSend();
}

// Once the session that a send started has joined, the next send goes to it. `id` is the session
// that took up the reference of that start. Not when something else is chosen by then, or late.
// It is not stored as the person's choice, and when it closes "Send to" is a new session again.
function followNewSession(id) {
  if (send.picked && send.picked.followed) {
    let now = send.picked.key.slice('claude:'.length);
    for (let step = 0; step < 100 && send.moved[now]; step += 1) now = send.moved[now];
    if (!send.claude.some((c) => c.id === now)) {
      send.picked = { key: 'new' };
      send.followed = '';
    }
  }
  if (send.follow && (performance.now() > send.follow.until || chosenTo().key !== 'start')) send.follow = null;
  const session = id && send.follow && send.claude.find((c) => c.id === id && c.joined);
  if (!session) return;
  send.follow = null;
  send.followed = `claude:${id}`;
  send.picked = { key: send.followed, name: session.name, followed: true };
  toast(`Send to is now ${session.name}.`);
}

async function pollListeners() {
  try {
    const found = await api('/api/listeners', { signal: AbortSignal.timeout(2500) });
    send.listeners = found.listeners;
    await pollClaude();
    send.polled = true;
  } catch {
    send.listeners = [];
    send.polled = false;
  }
  refreshSend();
  setTimeout(pollListeners, 2000);
}

// ---- connecting to Claude, which only the program's own window can do

let claudeSettings = null; // {file, connected, addition, stamp, refused, warning}

function showClaude() {
  const button = $('btn-claude');
  button.hidden = !claudeSettings || !(claudeSettings.offered || claudeSettings.connected || claudeSettings.old || claudeSettings.blocked);
  button.textContent = claudeSettings && claudeSettings.connected ? 'Disconnect from Claude'
    : claudeSettings && claudeSettings.old ? 'Update Claude connection' : 'Connect to Claude';
  refreshSendTo();
}

async function readClaude() {
  if (!(bridge() && bridge().claude_state)) return;
  try {
    const found = await bridge().claude_state(bridgeToken());
    claudeSettings = found.error ? null : found;
  } catch {
    claudeSettings = null;
  }
  showClaude();
}
window.addEventListener('focus', readClaude);

$('btn-claude').addEventListener('click', async () => {
  await readClaude(); // as the file is now
  const found = claudeSettings;
  if (!found) return;
  const title = found.connected ? 'Disconnect from Claude' : found.old ? 'Update Claude connection' : 'Connect to Claude';
  $('claude-title').textContent = title;
  $('btn-claude-remove').hidden = !found.old;
  $('claude-text').textContent = found.old
    ? `The connection in\n${found.file}\nis from an earlier version, and goes on working until you change it. This is how its entries will be, with one more that looks for the program's own reference in a prompt, so that a new session can be named. Everything else in the file keeps its value and order.`
    : found.connected
    ? `These entries are taken out of\n${found.file}\nEverything else in the file keeps its value and order. The waiting processes end.`
    : `This is added to\n${found.file}\nEverything else in the file keeps its value and order, and a copy of the file is kept beside it the first time. Each open Claude session then runs one small waiting process.`;
  $('claude-addition').textContent = found.addition;
  $('claude-error').textContent = found.refused || (!found.connected && found.blocked) || found.warning || '';
  $('btn-claude-do').textContent = found.connected ? 'Disconnect' : found.old ? 'Update' : 'Connect';
  // From source nothing is connected, only taken out.
  $('btn-claude-do').disabled = Boolean(found.refused) || !(found.connected || found.offered);
  $('dlg-claude').showModal();
  $('btn-claude-cancel').focus();
});

$('btn-claude-cancel').addEventListener('click', () => $('dlg-claude').close());

$('btn-claude-do').addEventListener('click', () => changeClaude(!claudeSettings.connected));
$('btn-claude-remove').addEventListener('click', () => changeClaude(false));

async function changeClaude(connect) {
  $('btn-claude-do').disabled = true;
  try {
    const found = await (connect
      ? bridge().claude_connect(bridgeToken(), claudeSettings.stamp)
      : bridge().claude_disconnect(bridgeToken()));
    if (found.error) throw new Error(found.error);
    claudeSettings = found;
    showClaude();
    $('dlg-claude').close();
    toast(connect ? 'Connected. Open sessions join by themselves.' : 'Disconnected from Claude.');
  } catch (error) {
    $('claude-error').textContent = error.message;
  }
}

// Marks a page wherever it is kept, so that undo cannot bring back an old mark.
function markSent(id, marks) {
  for (const pages of [doc.pages, ...undoStack.map((s) => s.pages), ...redoStack.map((s) => s.pages)]) {
    const p = pages.find((x) => x.id === id);
    if (p) Object.assign(p, marks);
  }
}

// Sends the open page, or every ticked one.
async function sendSketch(ticked) {
  if (send.busy) return;
  finishText();
  const to = chosenTo();
  if (to.off) return;
  // A double click, or a key held down, must not start a second session.
  if (to.start && performance.now() - send.startedAt < AGAIN_MS) return;
  if (to.start && startsItself() && send.start.unjoined
    && !(await confirmed('The session just started has not joined yet. Start another?', 'Start another'))) return;
  const waiting = eligible()[0];
  const sketch = doc;
  // What is on screen now, whatever is drawn, typed or switched while this runs.
  const pages = copyPages(sketch.pages);
  const chosen = pages.filter((p) => (ticked ? isTicked(p) : p.id === ui.pageId));
  const notes = sketch.notes;
  const choice = sketch.ask ? send.choice : null;
  if (!chosen.length && !(sketch.ask && (choice || notes.trim()))) {
    $('send-result').textContent = sketch.ask ? 'Choose an answer or write an overall note first.' : 'Add a scene first.';
    return;
  }
  send.busy = true;
  send.last = { plain: true }; // what is said about this send stays until the sketch is changed
  refreshSend();
  $('send-result').textContent = 'Saving and sending';
  $('paste-box').hidden = true;
  try {
    if (!sketch.id) markDirty();
    await flush();
    if (doc !== sketch) throw new Error('the sketch was closed before it could be sent.');
    // Another tab may have hidden something since this one last saved: nothing old may go out.
    if (sketch.revision && (await api(`/api/sketches/${sketch.id}/state`)).stamp !== sketch.stamp) {
      showConflict('changed');
      throw new Error(CONFLICTS.changed);
    }
    send.uploading = true;
    await uploadImages(sketch.id, pages);
    await picturesReady(chosen);
    const request = {
      target: to.paste ? 'new' : 'this',
      // A session that waits passes a send for a new session on, as it does its own.
      listener: to.wait || (to.paste && waiting ? waiting.id : null),
      session: to.session || null,
      choice,
      notes,
      pages: [],
    };
    // Taken now, when every picture has its saved name.
    const prints = chosen.map(fingerprint);
    for (const p of chosen) {
      const base = baseLayer(p);
      const original = await originalOf(sketch.id, p, base);
      const marked = isMarked(p);
      const drawn = marked || !original ? await uploadBlob(sketch.id, await canvasBlob(flattenOnce(p))) : null;
      const pins = pinsOf(p);
      const near = ui.closeups ? await makeCloseups(sketch.id, p, pins) : {};
      request.pages.push({ id: p.id, name: p.name, note: p.note || '', marked, drawn, original, layers: p.layers.filter((l) => l.visible && l !== base).map((l) => l.name), pins, ...near });
    }
    const answer = to.start
      ? await askClaude('claude_start', sketch.id, { choice, notes, pages: request.pages, folder: send.project, name: $('session-name').value, auto: startsItself(), remote: Boolean(send.remote) })
      : request.session
        ? await askClaude('claude_send', sketch.id, request)
        : await sendJson(`/api/sketches/${sketch.id}/send`, 'POST', request);
    send.uploading = false;
    const counted = (n, what) => `${n} ${what}${n === 1 ? '' : 's'}`;
    const close = request.pages.reduce((n, page) => n + (page.closeups || []).length, 0);
    const many = chosen.length ? `${counted(chosen.length, 'screenshot')}${close ? `, ${counted(close, 'close-up')}` : ''}` : 'your answer with no screenshots';
    if (answer.start) {
      send.last = { sketch: sketch.id, number: answer.send, many, name: 'a new Claude session', paste: answer.paste, start: answer.start, state: answer.state, problem: answer.problem };
      $('session-name').value = '';
      // "Send to" follows to the new session unless something else is chosen before it has joined.
      send.follow = { ref: answer.start, sketch: sketch.id, until: performance.now() + FOLLOW_MS };
      // Known before the next poll says so.
      send.start.unjoined = ['launching', 'asking'].includes(answer.state);
      send.startedAt = performance.now();
    } else if (answer.queued) {
      send.last = { sketch: sketch.id, number: answer.send, many, name: to.name, paste: answer.paste };
    } else if (answer.delivered) {
      $('send-result').textContent = `Sent ${many} (number ${answer.send}). The listening session has it.`;
    } else {
      $('send-result').textContent = `Saved ${many} as send ${answer.send}. No session has read it yet: it is unread, not lost. Paste this line into a session with your AI:`;
      $('paste-line').value = answer.paste;
      $('paste-box').hidden = false;
    }
    // Sending an answer marks the question answered, which is a new revision. A revision from
    // anywhere else is not adopted, or the next save would overwrite that work.
    if (answer.answered_now) {
      if (sketch.ask) sketch.ask.answered = true;
      if (answer.revision === sketch.revision + 1) Object.assign(sketch, { revision: answer.revision, stamp: answer.stamp, at: answer.at });
    }
    if (doc === sketch && chosen.length) {
      chosen.forEach((p, i) => markSent(p.id, { tick: null, sent: { send: answer.send, print: prints[i] } }));
      if (!sketch.readonly) markDirty(); // sent marks alone are no reason to ask for a copy
    }
    // After the open page, the next one that is still to be sent opens.
    if (!ticked && doc === sketch && chosen.length && ui.pageId === chosen[0].id && !drag && !textEdit) {
      const at = doc.pages.findIndex((p) => p.id === ui.pageId);
      const next = doc.pages.slice(at + 1).find((p) => !unchangedSinceSent(p));
      if (next) showPage(next.id);
    }
  } catch (error) {
    $('send-result').textContent = `Not sent: ${error.message}`;
  } finally {
    send.busy = send.uploading = false;
    // Saved once more now that nothing is on its way, so that a Redo made meanwhile, and what the
    // send itself uploaded, leave no copy of a hidden picture behind.
    if (sketch.scrub && doc === sketch && !sketch.readonly) markDirty();
    if (sketch.offerPage && doc === sketch) offerRemoveSent(sketch, sketch.offerPage).catch((error) => toast(error.message));
    delete sketch.offerPage;
    refreshPages(); // the sent marks, and the buttons
    pollClaude();
  }
}

// A key that is held down presses a button that starts something once, not again and again.
document.addEventListener('keydown', (event) => {
  if (event.repeat && event.key === 'Enter' && event.target.closest
    && event.target.closest('#btn-send, #btn-send-ticked, #btn-try-again, #btn-open-again, #dlg-ask button')) event.preventDefault();
}, true);
$('btn-send').addEventListener('click', () => sendSketch(false));
$('btn-send-ticked').addEventListener('click', () => sendSketch(true));
$('send-to').addEventListener('change', () => {
  const found = sendOptions().find((o) => o.key === $('send-to').value);
  if (!found) return;
  send.picked = { key: found.key, name: found.name };
  send.follow = null;
  store('sendTo', send.picked);
  refreshSend();
});
// A line that is pasted by hand takes the send out of the line, so that it does not arrive twice.
function lineTaken() {
  const last = send.last;
  if (last && last.sketch && !last.start && hasClaude()) actOnSend('claude_cancel', last.sketch, last.number);
}
$('paste-line').addEventListener('copy', lineTaken);
$('btn-paste-copy').addEventListener('click', async () => {
  try {
    await navigator.clipboard.writeText($('paste-line').value);
    toast('Line copied.');
    lineTaken();
  } catch {
    $('paste-line').select();
    toast('Press Ctrl+C to copy the selected line.');
  }
});

// ---------------------------------------------------------------- options

const SHORTCUT_KEYS = ['PrintScreen', ...Array.from({ length: 11 }, (_, i) => `F${i + 1}`), ...'ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789'];
const SHORTCUT_MODS = ['Ctrl', 'Shift', 'Alt'];

// What the window holds; the rows are only there in the window.
let shortcutNow = ''; // the one the window holds

const shortcutTicked = () => [...SHORTCUT_MODS.filter((mod) => $(`opt-${mod}`).checked), $('opt-key').value].join('+');

function showOptions(found) {
  $('opt-window').hidden = !found;
  if (!found) return;
  $('opt-error').textContent = found.error || found.problem || found.note || '';
  if (found.error) return;
  const names = found.shortcut.split('+');
  const key = names.pop();
  $('opt-shortcut-on').checked = found.shortcut_on;
  for (const mod of SHORTCUT_MODS) $(`opt-${mod}`).checked = names.includes(mod);
  $('opt-key').value = key;
  shortcutNow = found.shortcut;
  $('opt-use').disabled = true;
  for (const id of ['opt-key', ...SHORTCUT_MODS.map((mod) => `opt-${mod}`)]) $(id).disabled = !found.shortcut_on;
  $('opt-keep').checked = found.keep;
  $('opt-startup').checked = found.startup;
  $('opt-startup').disabled = !found.startup_offered || !found.keep;
}

async function setOptions(changes) {
  const found = await bridge().options_set(bridgeToken(), changes);
  if (!found.error) return showOptions(found);
  // Show what is really set, under why it was not changed.
  showOptions(await bridge().options_get(bridgeToken()));
  $('opt-error').textContent = found.error;
}

async function openOptions() {
  finishText();
  if (document.querySelector('dialog[open]')) return;
  $('opt-closeups').checked = ui.closeups;
  showOptions(null);
  $('dlg-options').showModal();
  $('btn-options-close').focus();
  if (bridge() && bridge().options_get) showOptions(await bridge().options_get(bridgeToken()));
}

// The shortcut another program has is asked about when the window is first there to ask in.
let shortcutAsked = false;

async function checkShortcut() {
  if (shortcutAsked || !(bridge() && bridge().options_get)) return;
  const found = await bridge().options_get(bridgeToken());
  if (shortcutAsked || !found.problem || document.querySelector('dialog[open]')) return;
  shortcutAsked = true;
  openOptions();
}

$('opt-key').replaceChildren(...SHORTCUT_KEYS.map((key) => new Option(key === 'PrintScreen' ? 'Print Screen' : key, key)));
for (const id of ['opt-key', ...SHORTCUT_MODS.map((mod) => `opt-${mod}`)]) {
  $(id).addEventListener('change', () => { $('opt-use').disabled = shortcutTicked() === shortcutNow; });
}
$('opt-use').addEventListener('click', () => setOptions({ shortcut: shortcutTicked() }));
for (const [id, name] of [['opt-shortcut-on', 'shortcut_on'], ['opt-keep', 'keep'], ['opt-startup', 'startup']]) {
  $(id).addEventListener('change', () => setOptions({ [name]: $(id).checked }));
}

$('btn-options').addEventListener('click', openOptions);
$('btn-options-close').addEventListener('click', () => $('dlg-options').close());
$('opt-closeups').addEventListener('change', () => {
  ui.closeups = $('opt-closeups').checked;
  store('closeups', ui.closeups);
});

// ---------------------------------------------------------------- top bar, tools and keys

for (const button of document.querySelectorAll('.tool')) {
  button.addEventListener('click', () => setTool(button.dataset.tool));
}
$('btn-undo').addEventListener('click', undo);
$('btn-redo').addEventListener('click', redo);

// Widths and heights are compared in interface pixels, so the layout also changes when a
// larger size leaves less room. style.css goes by these classes.
let narrow = null; // below 900 wide: the panel lies over the canvas and starts closed
let tiny = null; // below 600 wide: the review strip starts closed

function applyScale() {
  const fitted = clamp(Math.min(window.innerWidth / 1600, window.innerHeight / 900) ** 0.75, 1, 2.5);
  uiScale = fitted * ui.uiSize / 100;
  const root = document.documentElement;
  root.style.fontSize = `${16 * uiScale}px`;
  const width = window.innerWidth / uiScale;
  root.classList.toggle('compact', width < 1050);
  root.classList.toggle('narrow', width < 900);
  root.classList.toggle('tiny', width < 600);
  root.classList.toggle('short', window.innerHeight / uiScale < 720);
  const changedLayout = narrow !== (width < 900);
  narrow = width < 900;
  if (changedLayout) resetPanel();
  const small = width < 600;
  if (tiny !== small) {
    tiny = small;
    setStrip(!tiny && readStored('stripOpen', false) === true);
  }
  placeEditor();
  requestRender();
  scheduleThumbs();
}

function setUiSize(value) {
  ui.uiSize = value;
  store('uiSize', value);
  $('ui-size').value = String(value);
  applyScale();
}

function stepUiSize(by) {
  setUiSize(UI_SIZES[clamp(UI_SIZES.indexOf(ui.uiSize) + by, 0, UI_SIZES.length - 1)]);
}

$('ui-size').replaceChildren(...UI_SIZES.map((value) => new Option(`${value}%`, String(value))));
$('ui-size').addEventListener('change', () => {
  setUiSize(Number($('ui-size').value));
  $('ui-size').blur();
});

function togglePanel(show) {
  document.body.classList.toggle('no-panel', !show);
  $('btn-panel').setAttribute('aria-expanded', String(show));
  if (!narrow) store('panel', show); // the wide layout's choice is the one remembered
  requestRender();
}

const resetPanel = () => togglePanel(!narrow && readStored('panel', true));

$('btn-panel').addEventListener('click', () => togglePanel(document.body.classList.contains('no-panel')));
$('btn-show-send').addEventListener('click', () => {
  togglePanel(true);
  $('panel').scrollTop = $('send-section').offsetTop;
});

// A mouse click leaves no button focused, so Space pans and Enter does not press it again.
document.addEventListener('click', (event) => {
  const button = event.target.closest('button');
  if (button && event.detail > 0 && document.activeElement === button) button.blur();
});

document.addEventListener('keydown', (event) => {
  const command = event.ctrlKey || event.metaKey;
  const key = event.key.toLowerCase();
  if (command && key === 's') {
    event.preventDefault();
    finishText();
    if (!doc.id) markDirty();
    flush().catch((error) => toast(error.message));
    return;
  }
  // Interface size, in place of the browser's zoom. These work in text fields and dialogs too.
  if (command && ['+', '=', '-', '_', '0'].includes(key)) {
    event.preventDefault();
    if (key === '0') setUiSize(100);
    else stepUiSize(key === '-' || key === '_' ? -1 : 1);
    return;
  }
  if (document.querySelector('dialog[open]') || isTextField(event.target)) return;
  if (command) {
    if (key === 'z') {
      event.preventDefault();
      (event.shiftKey ? redo : undo)();
    } else if (key === 'y') {
      event.preventDefault();
      redo();
    } else if (key === 'c' && String(window.getSelection()) === '') {
      event.preventDefault();
      finishText();
      if (ui.area && page()) copyArea();
      else copyPicture();
    } else if (key === 'x') {
      event.preventDefault();
      cutArea();
    } else if (key === 'a') {
      event.preventDefault();
      selectAll();
    }
    return;
  }
  if (event.altKey) return;
  if (event.code === 'Space') {
    if (event.target.closest('button, input[type=radio], input[type=checkbox]')) return;
    event.preventDefault();
    ui.space = true;
    view.style.cursor = 'grab';
    requestRender();
  } else if (event.key === 'Escape') {
    const wait = shaping();
    if (wait) {
      event.preventDefault();
      shapeWait = null; // the number stays, a plain one, and its text is next
      if (drag && drag.kind === 'shape') drag = null;
      ui.selection = { layerId: wait.layerId, id: wait.object.id };
      refresh();
      focusNumber(wait.object.id);
      return;
    }
    if (drag && (drag.kind === 'hide' || (drag.kind === 'draw' && drag.live.objects[0].type === 'pin'))) {
      drag = null; // the pin being placed, or the area to hide, is dropped
      requestRender();
      return;
    }
    closePicker();
    ui.area = null;
    ui.selection = null;
    refresh();
  } else if (event.key === 'Delete' || event.key === 'Backspace') {
    event.preventDefault();
    if (selected()) deleteSelection();
    else if (ui.area && !drag) clearArea();
  } else if (event.key === 'PageUp' || event.key === 'PageDown') {
    if (event.target.closest('select, input[type=range], [role=slider]')) return;
    event.preventDefault();
    const next = doc.pages[doc.pages.findIndex((p) => p.id === ui.pageId) + (event.key === 'PageUp' ? -1 : 1)];
    if (next && !drag) showPage(next.id);
  } else if (ARROWS[event.key]) {
    if (event.target.closest('input, select') || drag || !selected()) return;
    event.preventDefault();
    const amount = event.shiftKey ? 10 : 1;
    nudge(ARROWS[event.key][0] * amount, ARROWS[event.key][1] * amount);
  } else if (key === '0') {
    fit();
    placeEditor();
    requestRender();
  } else if (key === 'x') {
    swapColors();
  } else if (key === '1') {
    zoomTo(1);
  } else if (TOOL_KEYS[key]) {
    setTool(TOOL_KEYS[key]);
  }
});

function releaseSpace() {
  if (!ui.space) return;
  ui.space = false;
  setTool(ui.tool);
}

document.addEventListener('keyup', (event) => { if (event.code === 'Space') releaseSpace(); });
window.addEventListener('blur', releaseSpace);

// ---------------------------------------------------------------- start

$('btn-repaired-ok').addEventListener('click', () => { $('repaired').hidden = true; });
$('dlg-converting').addEventListener('cancel', (event) => event.preventDefault());

// Waits, saying how far it is, while the sketches of an earlier version are converted.
async function waitForConversion() {
  const dialog = $('dlg-converting');
  for (;;) {
    const { converting } = await api('/api/converting');
    if (!converting) break;
    $('converting-text').textContent = `Converting your sketches, ${Math.min(converting.done + 1, converting.total)} of ${converting.total}`;
    if (!dialog.open) dialog.showModal();
    await new Promise((resolve) => setTimeout(resolve, 500));
  }
  if (dialog.open) dialog.close();
}

// What an earlier version's sketches could not be converted, said once.
async function showNotices() {
  const { notices } = await api('/api/notices');
  if (!notices.length) return;
  const text = `Not all sketches of the earlier version could be converted. They are still where they were.\n\n${notices.join('\n\n')}`;
  await question(text, [['OK', true]]);
  await sendJson('/api/notices', 'POST', {});
}

async function start() {
  $('hide-hint').textContent = HIDE_HINT;
  $('quick').replaceChildren(...QUICK_COLORS.map(swatch));
  $('ui-size').value = String(ui.uiSize);
  setStripHeight(Number(readStored('stripHeight', 11)) || 11);
  applyScale();
  setTool('pen');
  new ResizeObserver(requestRender).observe(stage);
  // Opening or resizing the strip and resizing the window all change the size of the row.
  new ResizeObserver(() => {
    revealCard();
    scheduleThumbs();
  }).observe($('pages'));
  window.addEventListener('resize', applyScale);
  showSaveState();
  refreshSend();
  // A bridge that never answers does not keep Send off: then it is what is known.
  if (send.looking) setTimeout(() => { send.looking = false; refreshSend(); }, 10000);
  pollListeners();
  showBridgeButtons(); // if the window's bridge was there before this ran
  const id = new URLSearchParams(window.location.search).get('sketch');
  try {
    await waitForConversion();
    if (id) await loadSketch(id);
  } catch (error) {
    toast(`That sketch could not be opened: ${error.message}`);
  }
  showNotices().catch((error) => toast(error.message));
}

start();
