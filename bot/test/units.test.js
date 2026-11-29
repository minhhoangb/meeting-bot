import assert from 'node:assert/strict';
import { test } from 'node:test';
import { ConsentRegistry } from '../src/consent.js';
import { DISCORD_MESSAGE_LIMIT, splitMessage } from '../src/messages.js';
import { buildManifest } from '../src/recorder.js';
import { WAV_HEADER_BYTES, wavHeader } from '../src/wav.js';
import { requestMinutes } from '../src/worker-client.js';

test('wav header describes 48 kHz stereo 16-bit PCM', () => {
  const header = wavHeader({ sampleRate: 48000, channels: 2, dataBytes: 1000 });
  assert.equal(header.length, WAV_HEADER_BYTES);
  assert.equal(header.toString('ascii', 0, 4), 'RIFF');
  assert.equal(header.readUInt32LE(4), 1036);
  assert.equal(header.readUInt16LE(22), 2);
  assert.equal(header.readUInt32LE(24), 48000);
  assert.equal(header.readUInt32LE(28), 48000 * 4);
  assert.equal(header.readUInt32LE(40), 1000);
});

test('consent can be given and withdrawn', () => {
  const consent = new ConsentRegistry();
  consent.accept('1', 'An');
  consent.accept('2', 'Bình');
  assert.equal(consent.withdraw('1'), true);
  assert.equal(consent.has('1'), false);
  assert.deepEqual(consent.participants(), { 2: 'Bình' });
});

test('long messages are split at line breaks within the Discord limit', () => {
  const lines = Array.from({ length: 300 }, (_, i) => `- Dòng ${i}: ${'x'.repeat(20)}`);
  const chunks = splitMessage(lines.join('\n'));
  assert.ok(chunks.length > 1);
  assert.ok(chunks.every((chunk) => chunk.length <= DISCORD_MESSAGE_LIMIT));
  assert.equal(chunks.join('\n'), lines.join('\n'));
});

test('a single line longer than the limit is hard-wrapped', () => {
  const chunks = splitMessage('y'.repeat(4500));
  assert.deepEqual(chunks.map((c) => c.length), [2000, 2000, 500]);
});

test('manifest lists segments in time order', () => {
  const manifest = buildManifest({
    sessionId: 's1',
    guildId: 'g',
    channelId: 'c',
    startedAt: '2026-12-01T00:00:00.000Z',
    participants: { 1: 'An' },
    segments: [
      { userId: '1', file: '1-5000.wav', startMs: 5000 },
      { userId: '1', file: '1-100.wav', startMs: 100 },
    ],
  });
  assert.deepEqual(manifest.segments.map((s) => s.startMs), [100, 5000]);
  assert.equal(manifest.sampleRate, 48000);
});

test('worker client returns the minutes or throws on errors', async () => {
  const ok = async () => new Response(JSON.stringify({ minutes_markdown: '# Biên bản' }), { status: 200 });
  assert.equal(await requestMinutes('http://w', 's1', ok), '# Biên bản');
  const fail = async () => new Response('boom', { status: 500 });
  await assert.rejects(requestMinutes('http://w', 's1', fail), /500/);
});
