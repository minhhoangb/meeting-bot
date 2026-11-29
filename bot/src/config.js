import path from 'node:path';
import { fileURLToPath } from 'node:url';

const repoRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..');

function required(name) {
  const value = process.env[name];
  if (!value) throw new Error(`Missing environment variable ${name} (see .env.example)`);
  return value;
}

export function loadConfig() {
  return {
    token: required('DISCORD_TOKEN'),
    clientId: required('DISCORD_CLIENT_ID'),
    guildId: required('DISCORD_GUILD_ID'),
    workerUrl: process.env.WORKER_URL || 'http://127.0.0.1:8001',
    // Shared with the Python worker, which reads the recordings from here.
    dataDir: path.resolve(repoRoot, process.env.DATA_DIR || 'data'),
    deleteAudio: (process.env.DELETE_AUDIO || 'true').toLowerCase() !== 'false',
  };
}
