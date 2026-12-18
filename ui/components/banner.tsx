import { Box, Text } from 'ink';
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

interface Span {
  text: string;
  color?: string;
  backgroundColor?: string;
}

function buildRows(): Span[][] {
  const rows: Span[][] = [];
  for (let y = 0; y < pixels.length; y += 2) {
    const top = pixels[y] ?? '';
    const bottom = pixels[y + 1] ?? '';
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

const sceneRows = buildRows();
const sceneWidth = pixels[0].length;
// Keep the full CLI launcher (<App> header + <Home> body + banner) strictly
// shorter than stdout.rows so Ink redraws never trigger scrollback erasure.
const minRows = sceneRows.length + 19;

export function Banner() {
  const { columns, rows } = useTerminalSize();
  if (columns < sceneWidth + 2 || rows < minRows) return null;

  return (
    <Box flexDirection="column" marginBottom={1}>
      {sceneRows.map((spans, row) => (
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
