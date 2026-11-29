import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import { mkdir, mkdtemp, readdir, readFile, rm, rmdir, writeFile } from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import { test } from 'node:test';
import { AudioReceiveStream, EndBehaviorType } from '@discordjs/voice';
import OpusScript from 'opusscript';
import { ConsentRegistry } from '../src/consent.js';
import { SessionRecorder } from '../src/recorder.js';

const metadata = {
  sessionId: '1764900000000-a1b2c3', guildId: 'g', channelId: 'c',
};

async function setup(t) {
  const sessionDir = await mkdtemp(path.join(os.tmpdir(), 'meeting-bot-recorder-'));
  const consent = new ConsentRegistry();
  const streams = new Map();
  const speaking = new EventEmitter();
  const connection = { receiver: {
    speaking,
    subscribe(userId) {
      const stream = new AudioReceiveStream({ end: { behavior: EndBehaviorType.Manual } });
      streams.set(userId, stream);
      return stream;
    },
  } };
  let time = 1764900000000;
  const recorder = new SessionRecorder({
    connection, sessionDir, isAllowed: (id) => consent.has(id), now: () => time += 20,
  });
  recorder.start();
  const encoder = new OpusScript(48000, 2, OpusScript.Application.VOIP);
  const packet = encoder.encode(Buffer.alloc(960 * 2 * 2), 960);
  encoder.delete();
  t.after(async () => {
    await recorder.stop({ ...metadata, participants: consent.participants() });
    assert.equal(path.dirname(sessionDir), path.resolve(os.tmpdir()));
    assert.ok(path.basename(sessionDir).startsWith('meeting-bot-recorder-'));
    await rm(sessionDir, { recursive: true, force: true });
  });
  const start = (id) => {
    speaking.emit('start', id);
    return streams.get(id);
  };
  const stop = () => recorder.stop({ ...metadata, participants: consent.participants() });
  const audioFiles = async () => (await readdir(sessionDir)).filter((file) => file.endsWith('.wav'));
  return { consent, recorder, streams, sessionDir, packet, start, stop, audioFiles };
}

test('speakers without consent are never subscribed or written', async (t) => {
  const { start, streams, stop, audioFiles } = await setup(t);
  start('1');
  assert.equal(streams.size, 0);
  assert.deepEqual((await stop()).segments, []);
  assert.deepEqual(await audioFiles(), []);
});

test('withdrawing during speech removes that audio and preserves other speakers', async (t) => {
  const { consent, recorder, sessionDir, packet, start, stop, audioFiles } = await setup(t);
  consent.accept('1', 'An');
  consent.accept('2', 'Bình');
  start('1').push(packet);
  const other = start('2');
  other.push(packet);
  other.push(null);
  consent.withdraw('1');
  await recorder.discardUser('1');
  const manifest = await stop();
  assert.deepEqual(manifest.segments.map((segment) => segment.userId), ['2']);
  assert.deepEqual(await audioFiles(), [manifest.segments[0].file]);
  const wav = await readFile(path.join(sessionDir, manifest.segments[0].file));
  assert.equal(wav.toString('ascii', 0, 4), 'RIFF');
  assert.equal(wav.readUInt32LE(40), 3840);
});

test('decoder failure leaves no audio after withdrawal', async (t) => {
  const { consent, recorder, packet, start, stop, audioFiles } = await setup(t);
  const errors = [];
  t.mock.method(console, 'error', (...args) => errors.push(args));
  consent.accept('1', 'An');
  const stream = start('1');
  stream.push(packet);
  stream.push(Buffer.from([255]));
  stream.push(null);
  assert.deepEqual((await stop()).segments, []);
  assert.equal(errors.length, 1);
  assert.deepEqual(await audioFiles(), []);
  consent.withdraw('1');
  await recorder.discardUser('1');
  assert.deepEqual(await audioFiles(), []);
});

test('a source stream error is handled and its audio is removed', async (t) => {
  const { consent, packet, start, stop, audioFiles } = await setup(t);
  const errors = [];
  t.mock.method(console, 'error', (...args) => errors.push(args));
  consent.accept('1', 'An');
  const stream = start('1');
  stream.push(packet);
  stream.destroy(new Error('receive failed'));
  assert.deepEqual((await stop()).segments, []);
  assert.equal(errors.length, 1);
  assert.deepEqual(await audioFiles(), []);
});

test('a user can consent again after withdrawal without restoring their old audio', async (t) => {
  const { consent, recorder, packet, start, stop, audioFiles } = await setup(t);
  consent.accept('1', 'An');
  start('1').push(packet);
  consent.withdraw('1');
  const discarded = recorder.discardUser('1');
  assert.equal(recorder.discardUser('1'), discarded);
  await discarded;
  assert.deepEqual(await audioFiles(), []);
  start('1');
  assert.deepEqual(await audioFiles(), []);
  consent.accept('1', 'An');
  const stream = start('1');
  stream.push(packet);
  stream.push(null);
  const manifest = await stop();
  assert.equal(manifest.segments.length, 1);
  assert.deepEqual(await audioFiles(), [manifest.segments[0].file]);
});

test('a failed deletion remains tracked so withdrawal can be retried', async (t) => {
  const { consent, recorder, sessionDir, packet, start, stop, audioFiles } = await setup(t);
  consent.accept('1', 'An');
  const stream = start('1');
  stream.push(packet);
  stream.push(null);
  const manifest = await stop();
  const filePath = path.join(sessionDir, manifest.segments[0].file);
  await rm(filePath);
  await mkdir(filePath);
  consent.withdraw('1');
  await assert.rejects(recorder.discardUser('1'));
  await rmdir(filePath);
  await writeFile(filePath, 'remaining audio');
  await recorder.discardUser('1');
  assert.deepEqual(await audioFiles(), []);
});

test('stopping while withdrawal is pending excludes the withdrawn audio', async (t) => {
  const { consent, recorder, packet, start, stop, audioFiles } = await setup(t);
  consent.accept('1', 'An');
  start('1').push(packet);
  consent.withdraw('1');
  const discarded = recorder.discardUser('1');
  const manifest = await stop();
  await discarded;
  assert.deepEqual(manifest.segments, []);
  assert.deepEqual(await audioFiles(), []);
});
