import { Box, Text } from 'ink';
import { useTerminalSize } from './primitives.js';

const palette: Record<string, string | undefined> = {
  '.': undefined,
  B: '#64748b',
  b: '#94a3b8',
  L: '#cbd5e1',
  I: '#475569',
  P: '#52525b',
  p: '#71717a',
  G: '#f59e0b',
  g: '#fde047',
  S: '#fdba74',
  s: '#fed7aa',
  W: '#f8fafc',
  w: '#e2e8f0',
  E: '#1e293b',
  T: '#92400e',
  t: '#b45309',
  C: '#22d3ee',
  c: '#67e8f9',
  K: '#1c1923',
  k: '#362f42',
  V: '#4c1d24',
  H: '#e2e8f0',
  h: '#94a3b8',
  f: '#64748b',
  D: '#991b1b',
  R: '#dc2626',
  O: '#f97316',
  Y: '#facc15',
  y: '#fef08a',
  M: '#3f3f46',
  m: '#52525b',
  N: '#71717a',
  U: '#27272a',
};

const pixels = [
  '.........bL.......................Hh...O..R...hH.........O.R..',
  '........bbBB........c............Hh...OYO.OR...Hh.......ROkOR.',
  '.......bBgbBB.....c.C.c......RO..fh..ROyYOR.O..hf......ROkVkOR',
  '......bbBBBBBB.....cWc......ROkR.fKkkROYYORkkkKf......ROkVVkOR',
  '.....GGGGGGGGGG...cCWCc..c..RkVkR.KkKkROORkKkKk......ROkVVVkOR',
  '...bBBBBBBBBBBBB...cCc....C.RkVVk.KkkKkKKkKkkkK.....ROkVVVVkOR',
  '.....BBsSsSsBB......t.....c..RkVk.KkYKkKKkKYkKk....ROkVVVVVkOR',
  '......sESsESs.......T.....C...RkK..KkkWKKWkkKK....ROkVVVkVkKOR',
  '......sWWWWWw.......t.....C....RK..KkkROORkkkK...ROkVVkRkVkOR.',
  '.....IWWWWWWwI......T....c......kK.KkKkKKkKkKK..ROkVkK..DkR...',
  '....PIbWWWWWbPPb..bbt....C..yO.kKkKKkKROYOkkKKkRDkkDR....R....',
  '...PIIbBWWWbbIIbbbbBT...c..OYyOkK.DKKKROyYOKKKDR.DR...........',
  '...PIIbGGGGGbII.....t......O..YO...DKkKROOKkKDR...............',
  '...PIbbBBBBBbbI.....T.....OY.......DKkkKKKKkkDR...............',
  '..PIIbbBBBBBBbII....t....yO........DKkKD..DKkKD...............',
  '..PIIbBBBBBBBBII....T..............DKkKD..DKkKD...............',
  '..IIbBBBBBBBBBBII...t.............DKkkKD..DKkkKD..............',
  'mNmMmNmMmNmMmNmMmNmNCmNmMmNmMmNmMmNmMmNmMmNmMmNOmNmMmNmMmNmMmN',
  'MMmMMmMMmMMmMMmMMmMMU....R.O..R.O....UMMmMMmMMmMMmMMmMMmMMmMMm',
  'UUMUUMUUMUUMUUMUUU......DROYO.ROYO......UUMUUMUUMUUMUUMUUMUUMU',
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
const minRows = sceneRows.length + 14;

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
