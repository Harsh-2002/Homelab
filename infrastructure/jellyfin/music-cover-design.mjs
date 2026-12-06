// Render a private JSON list of {title, artist, key, review} entries to numbered JPEGs.
import { createHash } from 'node:crypto';
import { mkdir, readFile, writeFile } from 'node:fs/promises';
import { createRequire } from 'node:module';
import { join } from 'node:path';

const [input, output] = process.argv.slice(2);
if (!input || !output) throw new Error('Usage: node music-cover-design.mjs <plan.json> <staging-directory>');
const require = createRequire(import.meta.url);
const { chromium } = require(process.env.PLAYWRIGHT_CORE || 'playwright-core');
const rows = JSON.parse(await readFile(input, 'utf8'));

function draw({ title, artist, seed, review }) {
  const canvas = document.createElement('canvas');
  canvas.width = canvas.height = 900;
  const ctx = canvas.getContext('2d');
  const tau = 2 * Math.PI;
  const palettes = [
    ['#171331', '#6550bb', '#ff9b82'], ['#072a2a', '#207b72', '#bce089'],
    ['#2d151e', '#a33d50', '#ffbf65'], ['#142642', '#276f97', '#a1e8ef'],
    ['#382417', '#a86135', '#f9d893'], ['#22233b', '#536aaf', '#ebadd8'],
    ['#253321', '#739046', '#f2cc79'], ['#32214d', '#813d82', '#f3abc5'],
  ];
  const [base, middle, light] = review ? ['#242831', '#545b69', '#bac4d7'] : palettes[seed % palettes.length];
  const backdrop = ctx.createLinearGradient(0, 900, 800, 10);
  backdrop.addColorStop(0, base);
  backdrop.addColorStop(1, middle);
  ctx.fillStyle = backdrop;
  ctx.fillRect(0, 0, 900, 900);

  const angle = ((seed >>> 12) % 30 - 15) * Math.PI / 180;
  ctx.save();
  ctx.beginPath();
  ctx.rect(48, 48, 804, 804);
  ctx.clip();
  ctx.translate(520 + (seed % 90), 315);
  ctx.rotate(angle);
  ctx.strokeStyle = light;
  ctx.fillStyle = light;
  ctx.lineWidth = 2;

  const pattern = review ? 2 : (seed >>> 8) % 3;
  for (let band = 0; band < 37; band++) {
    const progress = band / 36;
    ctx.globalAlpha = 0.16 + progress * 0.65;
    ctx.beginPath();
    if (pattern === 0) {
      const radius = 54 + band * 8;
      const start = progress * tau * 0.67 + angle;
      ctx.ellipse(0, 0, radius, radius * 0.84, 0, start, start + 4.8);
    } else if (pattern === 1) {
      const y = -335 + band * 17;
      ctx.moveTo(-530, y + 18 * band);
      ctx.bezierCurveTo(-255, y - 325, 140, y + 282, 470, y - 25);
    } else {
      const radius = 50 + band * 8;
      for (let point = 0; point < 6; point++) {
        const theta = tau * point / 5 + progress * 1.05;
        ctx.lineTo(Math.cos(theta) * radius, Math.sin(theta) * radius);
      }
    }
    ctx.stroke();
  }
  ctx.restore();

  let noise = seed || 1;
  for (let dot = 0; dot < 20000; dot++) {
    noise = (Math.imul(noise, 1664525) + 1013904223) >>> 0;
    const x = noise % 900;
    const y = (noise >>> 12) % 900;
    ctx.fillStyle = dot % 3 === 0 ? '#00000022' : '#ffffff14';
    ctx.fillRect(x, y, 1, 1);
  }

  const shade = ctx.createLinearGradient(0, 460, 0, 900);
  shade.addColorStop(0, `${base}00`);
  shade.addColorStop(0.44, `${base}e6`);
  shade.addColorStop(1, base);
  ctx.fillStyle = shade;
  ctx.fillRect(0, 460, 900, 440);
  ctx.strokeStyle = '#ffffff40';
  ctx.lineWidth = 1;
  ctx.strokeRect(48.5, 48.5, 803, 803);

  ctx.fillStyle = light;
  ctx.fillRect(76, 76, 29, 2);
  ctx.font = '600 19px "DejaVu Sans", sans-serif';
  ctx.fillText('L I B R A R Y   A R T W O R K', 76, 109);

  // Wrap at measured glyph widths. Shrink long titles before using a three-line crop.
  const words = (title.trim().match(/\S+/gu) || ['Untitled']);
  let lines;
  let size = 82;
  for (; size >= 39; size -= 3) {
    ctx.font = `bold ${size}px "DejaVu Sans", sans-serif`;
    lines = [];
    for (const word of words) {
      const last = lines.at(-1);
      const joined = last ? `${last} ${word}` : word;
      if (last && ctx.measureText(joined).width <= 744) lines[lines.length - 1] = joined;
      else lines.push(word);
    }
    if (lines.length <= 3 && lines.every(line => ctx.measureText(line).width <= 744)) break;
  }
  if (lines.length > 3) lines = [...lines.slice(0, 2), `${lines[2]}…`];
  const lineHeight = Math.round(size * 1.06);
  ctx.fillStyle = '#fff9f1';
  for (const [index, line] of lines.entries()) {
    ctx.fillText(line, 76, 742 - (lines.length - 1 - index) * lineHeight, 744);
  }
  ctx.fillStyle = light;
  ctx.fillRect(76, 771, 34, 3);
  ctx.font = '600 23px "DejaVu Sans", sans-serif';
  ctx.fillText(artist || 'MUSIC COLLECTION', 76, 811, 744);
  return canvas.toDataURL('image/jpeg', 0.91).split(',')[1];
}

await mkdir(output, { recursive: true, mode: 0o700 });
const browser = await chromium.launch(process.env.CHROMIUM_EXECUTABLE
  ? { executablePath: process.env.CHROMIUM_EXECUTABLE } : {});
try {
  const page = await browser.newPage({ offline: true });
  for (const [index, row] of rows.entries()) {
    const seed = createHash('sha256').update(row.key).digest().readUInt32LE(0);
    const image = await page.evaluate(draw, { ...row, seed });
    await writeFile(join(output, `${index}.jpg`), Buffer.from(image, 'base64'));
  }
} finally {
  await browser.close();
}
console.log(`Rendered ${rows.length} square covers`);
