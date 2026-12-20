import { Box, Text, useIsScreenReaderEnabled } from 'ink';
import { useTerminalSize } from './primitives.js';

const palette: Record<string, string | undefined> = {
  '.': undefined,
  L: '#cbd5e1',
  b: '#94a3b8',
  B: '#64748b',
  I: '#475569',
  P: '#334155',
  s: '#fed7aa',
  S: '#fdba74',
  E: '#0f172a',
  W: '#f8fafc',
  w: '#e2e8f0',
  t: '#b45309',
  T: '#78350f',
  X: '#e0f2fe',
  c: '#67e8f9',
  C: '#22d3ee',
  A: '#0284c7',
  K: '#18141f',
  k: '#2e263b',
  V: '#3b1219',
  H: '#e2e8f0',
  h: '#94a3b8',
  f: '#64748b',
  y: '#fef9c3',
  Y: '#facc15',
  O: '#f97316',
  R: '#dc2626',
  D: '#991b1b',
  d: '#5c1111',
  N: '#71717a',
  m: '#52525b',
  M: '#3f3f46',
  U: '#27272a',
  Q: '#38bdf8',
  q: '#9a3412',
};

const pixels = [
  '.........Lb..................................H....H..O..............RO......',
  '........LbB.................................Hh...Hh.OYO..R........ROkOOR....',
  '........bBB.............c...................fh..fh.ROyYOROR.....ROkVVVkOR...',
  '.......LbBBB..........c.C.c..................fK.fK.ROYYOOR....ROkVVVVVVkOR..',
  '.......bBBBB...........cXc......A...........KkKKkKKkROyOOR..ROkVVkVVVVVVkOR.',
  '......bBBBBB.........cCXWXCc.....C.........KKkKKkKKkKROORkROkVVVkKVVVVVVVkOR',
  '....bLPPPPPPLb........cCXCc.......c......KKkYykKKkKKkKKkKKkVVVVkKKVVVVVVVkOR',
  '..bLBBBBBBBBBBbL.......cCc........C.....KKkKKkKKkKKkROkKKkKVVVkKKKVVVVVVVkOR',
  '.....PIIBBIIP...........t.........c..O..KWkKKkKKkKKROyOKKkKVVkK.KkVVVVVVkOR.',
  '......IsSsEsB...........T..........C.Y..ROyYOKKkKKkKROkKKkKVkK..KkVVVVVkOR..',
  '......sSWWWwB...........t..........X.yO.RROkKKkKKROyYOkKKkKkK...RkVVVVkOR...',
  '.....PIWWWWwI...........T.........C.OYyO..kKKkKKkKROORkKKkKK.....RkVkkOR....',
  '....PIIWWWWwIBbBBbBBb..st.........C.O..YO.KkKKkKKkKkKKkKKkKK......D..DR.....',
  '....PIbBWWWbIBBBbBBbBBbsT........c.OY...yO.KkKKkKROyOKKkKKKD................',
  '...PIIbBWWwBBII.........t........C.yO...O..KkKKkKKROkKKkKKD.................',
  '...PIbBBbWbbBBI.........T.......c..O........DKkKKkKKkKKkKKD.................',
  '..PIIbBBBbbBBBI.........t......C..YO........DKkKKkK...KkKKD.................',
  '..PIbBBBBBBBBBI.........T......c..O.........DKkKKD.....DKkKD................',
  '.PIIbBBBBBBBBBI.........t.....A.............DKkKD.......DKkKD...............',
  '.PIbBBBBBBBBBBII........T..................DDkKKD.......DDkKKD..............',
  'mNmMmNmMmNmMmNmMmNmMmNmMQmNmMmNmMmNmMmNmMmNmNqNmMmNmMmNmMqNmMmNmMmNmMmNmMmNm',
  'MMmMMmMMmMMmMMmMMmMMmMMmMMmMMmMMmMMmMMmMMmMMmMMmMMmMMmMMmMMmMMmMMmMMmMMmMMmM',
  'UUMUUMUUMUUMUUMUUMUUMUU.....dR..O.YO..O.R.d.....UUMUUMUUMUUMUUMUUMUUMUUMUUMU',
  'UUUUUUUUUUUUUUUUUUU......dDROyYOYO..OYOyORDd.......UUUUUUUUUUUUUUUUUUUUUUUUU',
] as const;

type PixelPatch = readonly [number, number, string];

const frameOverlays: readonly (readonly PixelPatch[])[] = [
  [
    [52, 0, 'R'],
    [53, 0, 'Y'],
    [54, 0, 'O'],
    [57, 0, 'O'],
    [59, 0, 'R'],
    [67, 0, 'O'],
    [68, 0, 'Y'],
    [69, 0, 'R'],
    [70, 0, 'O'],
    [53, 1, 'y'],
    [54, 1, 'Y'],
    [55, 1, 'O'],
    [56, 1, 'O'],
    [57, 1, 'Y'],
    [58, 1, 'R'],
    [66, 1, 'O'],
    [67, 1, 'Y'],
    [70, 1, 'Y'],
    [71, 1, 'O'],
    [24, 2, 'A'],
    [53, 2, 'Y'],
    [54, 2, 'y'],
    [55, 2, 'Y'],
    [56, 2, 'O'],
    [64, 2, 'O'],
    [65, 2, 'Y'],
    [71, 2, 'Y'],
    [72, 2, 'O'],
    [22, 3, 'C'],
    [24, 3, 'X'],
    [26, 3, 'C'],
    [53, 3, 'y'],
    [21, 4, 'c'],
    [23, 4, 'X'],
    [25, 4, 'X'],
    [27, 4, 'c'],
    [32, 4, 'C'],
    [52, 4, 'Y'],
    [53, 4, 'y'],
    [54, 4, 'Y'],
    [73, 4, 'Y'],
    [21, 5, 'A'],
    [22, 5, 'c'],
    [26, 5, 'c'],
    [27, 5, 'A'],
    [33, 5, 'c'],
    [74, 5, 'Y'],
    [22, 6, 'C'],
    [23, 6, 'X'],
    [24, 6, 'W'],
    [25, 6, 'X'],
    [26, 6, 'C'],
    [34, 6, 'X'],
    [44, 6, 'y'],
    [45, 6, 'W'],
    [74, 6, 'Y'],
    [23, 7, 'C'],
    [24, 7, 'c'],
    [25, 7, 'C'],
    [34, 7, 'c'],
    [36, 7, 'y'],
    [34, 8, 'C'],
    [37, 8, 'y'],
    [38, 8, 'O'],
    [53, 8, 'Y'],
    [54, 8, 'y'],
    [55, 8, 'Y'],
    [35, 9, 'X'],
    [37, 9, 'y'],
    [38, 9, 'O'],
    [40, 9, 'O'],
    [41, 9, 'Y'],
    [43, 9, 'y'],
    [44, 9, 'Y'],
    [35, 10, 'c'],
    [37, 10, 'Y'],
    [38, 10, 'y'],
    [39, 10, 'O'],
    [40, 10, 'O'],
    [41, 10, 'Y'],
    [50, 10, 'Y'],
    [52, 10, 'y'],
    [53, 10, 'Y'],
    [34, 11, 'X'],
    [36, 11, 'Y'],
    [37, 11, 'y'],
    [38, 11, 'Y'],
    [39, 11, 'R'],
    [34, 12, 'c'],
    [36, 12, 'Y'],
    [37, 12, 'O'],
    [39, 12, 'O'],
    [40, 12, 'Y'],
    [33, 13, 'C'],
    [35, 13, 'Y'],
    [36, 13, 'O'],
    [39, 13, 'O'],
    [40, 13, 'Y'],
    [41, 13, 'R'],
    [50, 13, 'Y'],
    [52, 13, 'Y'],
    [33, 14, 'c'],
    [35, 14, 'O'],
    [36, 14, 'Y'],
    [39, 14, 'R'],
    [32, 15, 'C'],
    [35, 15, 'Y'],
    [36, 15, 'R'],
    [31, 16, 'c'],
    [34, 16, 'y'],
    [31, 17, 'C'],
    [34, 17, 'R'],
    [30, 18, 'c'],
    [28, 22, 'R'],
    [29, 22, 'O'],
    [31, 22, 'Y'],
    [32, 22, 'y'],
    [37, 22, 'Y'],
    [39, 22, 'O'],
    [41, 22, 'R'],
    [26, 23, 'R'],
    [27, 23, 'O'],
    [28, 23, 'Y'],
    [33, 23, 'y'],
    [34, 23, 'O'],
    [36, 23, 'Y'],
    [37, 23, 'y'],
    [39, 23, 'Y'],
  ],
  [
    [51, 0, 'O'],
    [52, 0, 'Y'],
    [53, 0, 'y'],
    [54, 0, 'O'],
    [56, 0, 'R'],
    [58, 0, 'O'],
    [66, 0, 'R'],
    [68, 0, 'O'],
    [69, 0, 'Y'],
    [71, 0, 'R'],
    [52, 1, 'Y'],
    [53, 1, 'y'],
    [54, 1, 'y'],
    [55, 1, 'O'],
    [56, 1, 'R'],
    [57, 1, 'O'],
    [71, 1, 'Y'],
    [24, 2, 'X'],
    [51, 2, 'O'],
    [52, 2, 'Y'],
    [56, 2, 'Y'],
    [57, 2, 'R'],
    [63, 2, 'R'],
    [64, 2, 'O'],
    [72, 2, 'Y'],
    [73, 2, 'R'],
    [23, 3, 'C'],
    [24, 3, 'X'],
    [25, 3, 'C'],
    [52, 3, 'Y'],
    [53, 3, 'y'],
    [54, 3, 'y'],
    [55, 3, 'Y'],
    [73, 3, 'O'],
    [22, 4, 'c'],
    [23, 4, 'X'],
    [24, 4, 'W'],
    [25, 4, 'X'],
    [26, 4, 'c'],
    [31, 4, 'A'],
    [32, 4, 'c'],
    [52, 4, 'O'],
    [53, 4, 'Y'],
    [74, 4, 'Y'],
    [21, 5, 'C'],
    [22, 5, 'X'],
    [23, 5, 'W'],
    [25, 5, 'W'],
    [26, 5, 'X'],
    [27, 5, 'C'],
    [33, 5, 'X'],
    [75, 5, 'Y'],
    [22, 6, 'X'],
    [23, 6, 'W'],
    [24, 6, 'W'],
    [25, 6, 'W'],
    [26, 6, 'X'],
    [44, 6, 'W'],
    [75, 6, 'Y'],
    [23, 7, 'X'],
    [24, 7, 'c'],
    [25, 7, 'X'],
    [34, 7, 'X'],
    [75, 7, 'Y'],
    [34, 8, 'X'],
    [37, 8, 'R'],
    [54, 8, 'W'],
    [55, 8, 'Y'],
    [35, 9, 'W'],
    [37, 9, 'O'],
    [38, 9, 'R'],
    [40, 9, 'Y'],
    [41, 9, 'y'],
    [42, 9, 'W'],
    [43, 9, 'y'],
    [35, 10, 'W'],
    [36, 10, 'y'],
    [38, 10, 'Y'],
    [39, 10, 'O'],
    [40, 10, 'Y'],
    [41, 10, 'O'],
    [50, 10, 'y'],
    [51, 10, 'W'],
    [52, 10, 'y'],
    [34, 11, 'W'],
    [35, 11, 'y'],
    [36, 11, 'W'],
    [37, 11, 'y'],
    [38, 11, 'O'],
    [39, 11, 'R'],
    [34, 12, 'X'],
    [35, 12, 'Y'],
    [36, 12, 'y'],
    [37, 12, 'O'],
    [38, 12, 'Y'],
    [39, 12, 'y'],
    [33, 13, 'X'],
    [34, 13, 'y'],
    [36, 13, 'R'],
    [39, 13, 'Y'],
    [50, 13, 'y'],
    [51, 13, 'W'],
    [52, 13, 'Y'],
    [33, 14, 'c'],
    [34, 14, 'Y'],
    [39, 14, 'O'],
    [40, 14, 'R'],
    [32, 15, 'X'],
    [34, 15, 'O'],
    [35, 15, 'Y'],
    [36, 15, 'R'],
    [31, 16, 'c'],
    [33, 16, 'Y'],
    [34, 16, 'y'],
    [35, 16, 'R'],
    [33, 17, 'O'],
    [34, 17, 'Y'],
    [30, 18, 'C'],
    [28, 22, 'O'],
    [29, 22, 'Y'],
    [30, 22, 'R'],
    [32, 22, 'y'],
    [33, 22, 'Y'],
    [34, 22, 'y'],
    [35, 22, 'Y'],
    [37, 22, 'O'],
    [38, 22, 'Y'],
    [40, 22, 'O'],
    [41, 22, 'R'],
    [26, 23, 'O'],
    [27, 23, 'Y'],
    [28, 23, 'y'],
    [29, 23, 'Y'],
    [30, 23, 'y'],
    [31, 23, 'Y'],
    [32, 23, 'O'],
    [33, 23, 'Y'],
    [34, 23, 'y'],
    [35, 23, 'Y'],
    [36, 23, 'y'],
    [39, 23, 'Y'],
  ],
  [
    [51, 0, 'R'],
    [52, 0, 'O'],
    [55, 0, 'R'],
    [57, 0, 'R'],
    [67, 0, 'R'],
    [55, 1, 'R'],
    [56, 1, 'O'],
    [70, 1, 'R'],
    [24, 2, 'C'],
    [52, 2, 'R'],
    [53, 2, 'O'],
    [55, 2, 'y'],
    [56, 2, 'O'],
    [57, 2, 'R'],
    [22, 3, 'A'],
    [24, 3, 'c'],
    [26, 3, 'A'],
    [31, 3, 'A'],
    [52, 3, 'R'],
    [53, 3, 'O'],
    [56, 3, 'R'],
    [23, 4, 'C'],
    [25, 4, 'C'],
    [54, 4, 'Y'],
    [55, 4, 'R'],
    [21, 5, 'A'],
    [23, 5, 'c'],
    [24, 5, 'X'],
    [25, 5, 'c'],
    [27, 5, 'A'],
    [22, 6, 'A'],
    [26, 6, 'A'],
    [34, 6, 'C'],
    [45, 6, 'Y'],
    [23, 7, 'A'],
    [25, 7, 'A'],
    [34, 7, 'c'],
    [74, 7, 'R'],
    [34, 8, 'C'],
    [38, 8, 'R'],
    [53, 8, 'O'],
    [54, 8, 'Y'],
    [55, 8, 'O'],
    [35, 9, 'c'],
    [37, 9, 'O'],
    [38, 9, 'Y'],
    [42, 9, 'Y'],
    [43, 9, 'O'],
    [44, 9, 'R'],
    [35, 10, 'c'],
    [37, 10, 'O'],
    [38, 10, 'Y'],
    [39, 10, 'O'],
    [51, 10, 'Y'],
    [52, 10, 'O'],
    [53, 10, 'R'],
    [36, 11, 'R'],
    [37, 11, 'O'],
    [38, 11, 'Y'],
    [36, 12, 'R'],
    [37, 12, 'O'],
    [35, 13, 'R'],
    [36, 13, 'O'],
    [39, 13, 'O'],
    [40, 13, 'Y'],
    [51, 13, 'Y'],
    [52, 13, 'R'],
    [35, 14, 'R'],
    [39, 14, 'R'],
    [40, 14, 'R'],
    [32, 15, 'A'],
    [35, 15, 'R'],
    [34, 16, 'O'],
    [35, 16, 'R'],
    [31, 17, 'A'],
    [34, 17, 'D'],
    [29, 19, 'A'],
    [31, 22, 'O'],
    [32, 22, 'Y'],
    [34, 22, 'O'],
    [36, 22, 'Y'],
    [41, 22, 'd'],
    [26, 23, 'd'],
    [29, 23, 'Y'],
    [30, 23, 'O'],
    [31, 23, 'Y'],
    [32, 23, 'y'],
    [34, 23, 'R'],
    [38, 23, 'y'],
    [39, 23, 'O'],
    [40, 23, 'R'],
    [41, 23, 'd'],
  ],
];

function applyOverlay(base: readonly string[], patches: readonly PixelPatch[]): string[] {
  const rows = base.map((row) => row.split(''));
  for (const [x, y, ch] of patches) {
    if (rows[y]) rows[y][x] = ch;
  }
  return rows.map((row) => row.join(''));
}

interface Span {
  text: string;
  color?: string;
  backgroundColor?: string;
}

function buildRows(grid: readonly string[]): Span[][] {
  const rows: Span[][] = [];
  for (let y = 0; y < grid.length; y += 2) {
    const top = grid[y] ?? '';
    const bottom = grid[y + 1] ?? '';
    const spans: Span[] = [];
    for (let x = 0; x < top.length; x += 1) {
      const fg = palette[top[x] ?? '.'];
      const bg = palette[bottom[x] ?? '.'];
      let ch: string;
      let color: string | undefined;
      let backgroundColor: string | undefined;
      if (fg && bg) {
        if (fg === bg) {
          ch = '█';
          color = fg;
        } else {
          ch = '▀';
          color = fg;
          backgroundColor = bg;
        }
      } else if (fg) {
        ch = '▀';
        color = fg;
      } else if (bg) {
        ch = '▄';
        color = bg;
      } else {
        ch = ' ';
      }
      const prev = spans[spans.length - 1];
      if (prev && prev.color === color && prev.backgroundColor === backgroundColor) {
        prev.text += ch;
      } else {
        spans.push({ text: ch, color, backgroundColor });
      }
    }
    rows.push(spans);
  }
  return rows;
}

const sceneFrames: readonly Span[][][] = [
  buildRows(pixels),
  ...frameOverlays.map((patches) => buildRows(applyOverlay(pixels, patches))),
];
const sceneWidth = pixels[0].length;
// Keep the full CLI launcher (<App> header + <Home> body + banner) strictly
// shorter than stdout.rows so Ink redraws never trigger scrollback erasure.
const minRows = sceneFrames[0]!.length + 19;

export const BANNER_FRAME_COUNT = sceneFrames.length;
export const BANNER_INTERVAL_MS = 300;

export function bannerFits(columns: number, rows: number): boolean {
  return columns >= sceneWidth + 2 && rows >= minRows;
}

export function Banner({ frame = 0 }: { frame?: number }) {
  const { columns, rows } = useTerminalSize();
  const isScreenReaderEnabled = useIsScreenReaderEnabled();
  if (isScreenReaderEnabled || !bannerFits(columns, rows)) return null;
  const active =
    sceneFrames[((frame % sceneFrames.length) + sceneFrames.length) % sceneFrames.length]!;

  return (
    <Box flexDirection="column" marginBottom={1}>
      {active.map((spans, row) => (
        <Text key={row}>
          {spans.map((span, col) => (
            <Text key={col} color={span.color} backgroundColor={span.backgroundColor}>
              {span.text}
            </Text>
          ))}
        </Text>
      ))}
    </Box>
  );
}
