import { Box, Text } from 'ink';
import { useTerminalSize } from './primitives.js';

const scene = [
  ['     /\\         ', '*', '            /\\     /\\'],
  ['    /__\\        ', '+', '         ___/  \\_M_/  \\___'],
  ['   ( o> )       ', '|', '        / _/\\/\\ (v v) /\\/\\_\\'],
  ['   /|~~|\\_______', '|', '        \\/      \\_V_/     \\/'],
  ['  /_|__|_\\      ', '|', '             : /###\\ :'],
  ['    /  \\        ', '|', '          . : /#/#\\#\\ : .'],
];
const bridge = '==========\\_____|___________/==============';
const sceneWidth = Math.max(bridge.length, ...scene.map((line) => line.join('').length));

export function Banner() {
  const { columns, rows } = useTerminalSize();
  if (columns < sceneWidth + 2 || rows < 22) return null;

  return (
    <Box flexDirection="column" marginBottom={1}>
      {scene.map(([wizard, staff, balrog], row) => (
        <Text key={row}>
          <Text bold>{wizard}</Text>
          <Text color="greenBright">{staff}</Text>
          <Text color="#ffa657">{balrog}</Text>
        </Text>
      ))}
      <Text dimColor>{bridge}</Text>
    </Box>
  );
}
