// Discord rejects messages over 2000 characters, so long minutes are split at line breaks.
export const DISCORD_MESSAGE_LIMIT = 2000;

export function splitMessage(text, limit = DISCORD_MESSAGE_LIMIT) {
  const chunks = [];
  let current = '';
  for (const line of text.split('\n')) {
    for (const piece of hardWrap(line, limit)) {
      const candidate = current ? `${current}\n${piece}` : piece;
      if (candidate.length <= limit) {
        current = candidate;
      } else {
        chunks.push(current);
        current = piece;
      }
    }
  }
  if (current) chunks.push(current);
  return chunks;
}

function hardWrap(line, limit) {
  if (line.length <= limit) return [line];
  const pieces = [];
  for (let i = 0; i < line.length; i += limit) pieces.push(line.slice(i, i + limit));
  return pieces;
}
