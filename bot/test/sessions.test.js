import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import { access, mkdir, mkdtemp, readdir, readFile, rm, rmdir, writeFile } from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import { test } from 'node:test';
import { MessageFlags, PermissionFlagsBits, PermissionsBitField } from 'discord.js';
import { AudioReceiveStream, EndBehaviorType, VoiceConnectionStatus } from '@discordjs/voice';
import OpusScript from 'opusscript';
import { handleConsent } from '../src/consent.js';
import { createSessionHandlers } from '../src/sessions.js';

function interaction(t, { userId = 'owner', guildId = 'g', permissions = 0n } = {}) {
  const message = { edit: t.mock.fn(async () => {}) };
  return {
    guildId, guild: { voiceAdapterCreator: {} }, user: { id: userId, username: userId },
    member: { displayName: userId, voice: { channel: { id: 'v', name: 'Họp' } } },
    memberPermissions: new PermissionsBitField(permissions),
    channel: { send: t.mock.fn(async () => {}) },
    reply: t.mock.fn(async () => {}),
    deferReply: t.mock.fn(async () => {}),
    editReply: t.mock.fn(async () => message),
    message,
  };
}

async function setup(t, { deleteAudio = true } = {}) {
  const dataDir = await mkdtemp(path.join(os.tmpdir(), 'meeting-bot-sessions-'));
  t.after(async () => {
    assert.equal(path.dirname(dataDir), path.resolve(os.tmpdir()));
    assert.ok(path.basename(dataDir).startsWith('meeting-bot-sessions-'));
    await rm(dataDir, { recursive: true, force: true });
  });
  t.mock.method(console, 'error', () => {});
  const config = { dataDir, workerUrl: 'http://worker', deleteAudio };
  const sessions = new Map();
  const connection = {
    state: { status: VoiceConnectionStatus.Ready },
    destroy: t.mock.fn(() => { connection.state.status = VoiceConnectionStatus.Destroyed; }),
  };
  const recorder = {
    start: t.mock.fn(),
    stop: t.mock.fn(async () => ({ segments: [{ userId: 'owner', file: 'audio.wav', startMs: 0 }] })),
    discardUser: t.mock.fn(async () => {}),
  };
  const deps = {
    join: t.mock.fn(() => connection),
    waitForReady: t.mock.fn(async () => {}),
    createRecorder: t.mock.fn(() => recorder),
    processMinutes: t.mock.fn(async () => '# Biên bản'),
  };
  const handlers = createSessionHandlers(config, sessions, deps);
  const owner = interaction(t);
  const begin = async () => {
    await handlers.handleJoin(owner);
    const session = sessions.get('g');
    await writeFile(path.join(session.sessionDir, 'audio.wav'), 'test audio');
    return session;
  };
  return { ...handlers, config, sessions, connection, recorder, deps, owner, begin };
}

test('join acknowledges first, posts consent, then starts recording', async (t) => {
  const { handleJoin, sessions, deps, recorder, owner } = await setup(t);
  deps.waitForReady.mock.mockImplementation(async () => {
    assert.equal(owner.deferReply.mock.callCount(), 1);
    assert.equal(owner.editReply.mock.callCount(), 0);
    assert.equal(sessions.get('g').state, 'joining');
    assert.equal(recorder.start.mock.callCount(), 0);
  });
  await handleJoin(owner);
  const session = sessions.get('g');
  assert.equal(session.state, 'recording');
  assert.equal(session.ownerId, 'owner');
  assert.equal(session.consentMessage, owner.message);
  assert.equal(recorder.start.mock.callCount(), 1);
  const options = deps.createRecorder.mock.calls[0].arguments[0];
  assert.equal(options.isAllowed('owner'), false);
  session.consent.accept('owner', 'An');
  assert.equal(options.isAllowed('owner'), true);
  const buttons = owner.editReply.mock.calls[0].arguments[0].components[0].toJSON().components;
  assert.ok(buttons.every((button) => button.custom_id.endsWith(session.sessionId)));
});

test('two joins cannot reserve the same guild even before acknowledgement finishes', async (t) => {
  const { handleJoin, sessions, deps, owner } = await setup(t);
  const gate = Promise.withResolvers();
  owner.deferReply.mock.mockImplementation(() => gate.promise);
  const first = handleJoin(owner);
  const second = interaction(t, { userId: 'other' });
  await handleJoin(second);
  assert.equal(sessions.get('g').ownerId, 'owner');
  assert.equal(deps.join.mock.callCount(), 0);
  assert.equal(second.deferReply.mock.callCount(), 0);
  assert.equal(second.reply.mock.calls[0].arguments[0].flags, MessageFlags.Ephemeral);
  gate.resolve();
  await first;
  assert.equal(deps.join.mock.callCount(), 1);
});

for (const kind of ['no voice', 'no guild']) {
  test(`join rejects ${kind} without creating a session`, async (t) => {
    const { handleJoin, sessions, deps, owner } = await setup(t);
    if (kind === 'no voice') owner.member.voice.channel = null;
    else owner.guildId = null;
    await handleJoin(owner);
    assert.equal(sessions.size, 0);
    assert.equal(deps.join.mock.callCount(), 0);
    assert.equal(owner.reply.mock.callCount(), 1);
  });
}

for (const stage of ['acknowledgement', 'connect', 'ready', 'recorder', 'consent message', 'start']) {
  test(`join failure at ${stage} releases its reservation and closes any connection`, async (t) => {
    const { handleJoin, config, sessions, deps, connection, recorder, owner } = await setup(t);
    const fail = () => { throw new Error(`failed ${stage}`); };
    if (stage === 'acknowledgement') owner.deferReply.mock.mockImplementation(fail);
    if (stage === 'connect') deps.join.mock.mockImplementation(fail);
    if (stage === 'ready') deps.waitForReady.mock.mockImplementation(fail);
    if (stage === 'recorder') deps.createRecorder.mock.mockImplementation(fail);
    if (stage === 'consent message') owner.editReply.mock.mockImplementation(fail);
    if (stage === 'start') recorder.start.mock.mockImplementation(fail);
    await assert.rejects(handleJoin(owner), /failed/);
    assert.equal(sessions.size, 0);
    const dirs = await readdir(path.join(config.dataDir, 'sessions')).catch((error) => {
      if (error.code === 'ENOENT') return [];
      throw error;
    });
    assert.deepEqual(dirs, []);
    assert.equal(connection.destroy.mock.callCount(), ['acknowledgement', 'connect'].includes(stage) ? 0 : 1);
    if (stage === 'start') assert.equal(owner.message.edit.mock.callCount(), 1);
  });
}

test('a failed connection cleanup during join keeps a session that /stop can close', async (t) => {
  const { handleJoin, handleStop, sessions, deps, connection, recorder, owner } = await setup(t);
  deps.waitForReady.mock.mockImplementation(() => { throw new Error('not ready'); });
  connection.destroy.mock.mockImplementationOnce(() => { throw new Error('close failed'); });
  await assert.rejects(handleJoin(owner), /not ready/);
  assert.equal(sessions.get('g').state, 'stop_failed');
  await handleStop(interaction(t));
  assert.equal(sessions.size, 0);
  assert.equal(connection.state.status, VoiceConnectionStatus.Destroyed);
  assert.equal(recorder.stop.mock.callCount(), 0);
  assert.equal(deps.processMinutes.mock.callCount(), 0);
});

test('directory creation failure releases the join reservation without connecting', async (t) => {
  const { config, handleJoin, sessions, deps, owner } = await setup(t);
  config.dataDir = path.join(config.dataDir, 'blocked');
  await writeFile(config.dataDir, 'not a directory');
  await assert.rejects(handleJoin(owner));
  assert.equal(sessions.size, 0);
  assert.equal(deps.join.mock.callCount(), 0);
});

test('join rollback blocks competing commands until its cleanup finishes', async (t) => {
  const { handleJoin, handleStop, sessions, recorder, owner } = await setup(t);
  const gate = Promise.withResolvers();
  const entered = Promise.withResolvers();
  t.after(() => gate.resolve({ segments: [] }));
  recorder.start.mock.mockImplementation(() => { throw new Error('start failed'); });
  recorder.stop.mock.mockImplementation(() => { entered.resolve(); return gate.promise; });
  const failedJoin = assert.rejects(handleJoin(owner), /start failed/);
  await entered.promise;
  assert.equal(sessions.get('g').state, 'stopping');
  const stopRequest = interaction(t);
  await handleStop(stopRequest);
  const joinRequest = interaction(t);
  await handleJoin(joinRequest);
  assert.equal(stopRequest.deferReply.mock.callCount(), 0);
  assert.equal(joinRequest.deferReply.mock.callCount(), 0);
  assert.equal(recorder.stop.mock.callCount(), 1);
  gate.resolve({ segments: [] });
  await failedJoin;
  assert.equal(sessions.size, 0);
});

for (const role of ['owner', 'manager', 'administrator']) {
  test(`${role} can stop the meeting and results go to the original channel`, async (t) => {
    const { handleStop, sessions, connection, deps, owner, begin } = await setup(t);
    const session = await begin();
    const requester = interaction(t, {
      userId: role === 'owner' ? 'owner' : 'other',
      permissions: role === 'manager' ? PermissionFlagsBits.ManageGuild : role === 'administrator' ? PermissionFlagsBits.Administrator : 0n,
    });
    await handleStop(requester);
    assert.equal(requester.deferReply.mock.callCount(), 1);
    assert.equal(connection.state.status, VoiceConnectionStatus.Destroyed);
    assert.equal(sessions.size, 0);
    assert.equal(deps.processMinutes.mock.calls[0].arguments[1], session.sessionId);
    assert.equal(owner.channel.send.mock.calls[0].arguments[0], '# Biên bản');
    assert.equal(requester.channel.send.mock.callCount(), 0);
    assert.ok(owner.message.edit.mock.calls[0].arguments[0].components[0].toJSON().components.every((button) => button.disabled));
    await assert.rejects(access(session.sessionDir), { code: 'ENOENT' });
  });
}

test('another participant cannot stop even when they are in the same voice channel', async (t) => {
  const { handleStop, sessions, recorder, connection, begin } = await setup(t);
  const session = await begin();
  const outsider = interaction(t, { userId: 'other' });
  await handleStop(outsider);
  assert.equal(sessions.get('g'), session);
  assert.equal(session.state, 'recording');
  assert.equal(recorder.stop.mock.callCount(), 0);
  assert.equal(connection.destroy.mock.callCount(), 0);
  assert.equal(outsider.reply.mock.calls[0].arguments[0].flags, MessageFlags.Ephemeral);
});

test('stop without a session responds immediately without starting work', async (t) => {
  const { handleStop, recorder } = await setup(t);
  const requester = interaction(t);
  await handleStop(requester);
  assert.equal(requester.reply.mock.callCount(), 1);
  assert.equal(requester.deferReply.mock.callCount(), 0);
  assert.equal(recorder.stop.mock.callCount(), 0);
});

test('stop cannot interrupt a join that is still connecting', async (t) => {
  const { handleJoin, handleStop, sessions, deps, owner } = await setup(t);
  const gate = Promise.withResolvers();
  const entered = Promise.withResolvers();
  deps.waitForReady.mock.mockImplementation(() => { entered.resolve(); return gate.promise; });
  const joining = handleJoin(owner);
  await entered.promise;
  const requester = interaction(t);
  await handleStop(requester);
  assert.equal(sessions.get('g').state, 'joining');
  assert.equal(requester.deferReply.mock.callCount(), 0);
  gate.resolve();
  await joining;
});

test('concurrent stop and join commands cannot replace a session while stop is acknowledging', async (t) => {
  const { handleJoin, handleStop, sessions, recorder, begin } = await setup(t);
  const session = await begin();
  const gate = Promise.withResolvers();
  const requester = interaction(t);
  requester.deferReply.mock.mockImplementation(() => gate.promise);
  const stopping = handleStop(requester);
  await handleStop(interaction(t));
  const joining = interaction(t);
  await handleJoin(joining);
  assert.equal(sessions.get('g'), session);
  assert.equal(session.state, 'stopping');
  assert.equal(recorder.stop.mock.callCount(), 0);
  assert.equal(joining.deferReply.mock.callCount(), 0);
  gate.resolve();
  await stopping;
  assert.equal(recorder.stop.mock.callCount(), 1);
});

test('failed stop acknowledgement keeps the recording available to retry', async (t) => {
  const { handleStop, sessions, connection, recorder, begin } = await setup(t);
  const session = await begin();
  const requester = interaction(t);
  requester.deferReply.mock.mockImplementation(() => { throw new Error('ack failed'); });
  await assert.rejects(handleStop(requester), /ack failed/);
  assert.equal(sessions.get('g'), session);
  assert.equal(session.state, 'recording');
  assert.equal(recorder.stop.mock.callCount(), 0);
  assert.equal(connection.destroy.mock.callCount(), 0);
  await handleStop(interaction(t));
  assert.equal(sessions.size, 0);
});

test('finalization failure retains the session even if the failure notification also fails', async (t) => {
  const { handleStop, sessions, connection, recorder, owner, begin } = await setup(t);
  const session = await begin();
  recorder.stop.mock.mockImplementation(() => { throw new Error('manifest failed'); });
  const requester = interaction(t);
  requester.editReply.mock.mockImplementation(() => { throw new Error('notification failed'); });
  await assert.rejects(handleStop(requester), /notification failed/);
  assert.equal(sessions.get('g'), session);
  assert.equal(session.state, 'stop_failed');
  assert.equal(connection.state.status, VoiceConnectionStatus.Destroyed);
  assert.equal(owner.message.edit.mock.callCount(), 1);
  await access(path.join(session.sessionDir, 'audio.wav'));
});

test('a failed connection close after recording finalization keeps audio and can be retried', async (t) => {
  const { handleStop, sessions, connection, deps, begin } = await setup(t);
  const session = await begin();
  connection.destroy.mock.mockImplementationOnce(() => { throw new Error('close failed'); });
  await handleStop(interaction(t));
  assert.equal(sessions.get('g').state, 'stop_failed');
  assert.equal(deps.processMinutes.mock.callCount(), 0);
  await access(path.join(session.sessionDir, 'audio.wav'));
  await handleStop(interaction(t));
  assert.equal(sessions.size, 0);
  assert.equal(connection.state.status, VoiceConnectionStatus.Destroyed);
  assert.equal(deps.processMinutes.mock.callCount(), 1);
});

test('failed progress and button edits do not block finalization or delivery', async (t) => {
  const { handleStop, sessions, deps, owner, begin } = await setup(t);
  await begin();
  owner.message.edit.mock.mockImplementation(() => { throw new Error('message deleted'); });
  const requester = interaction(t);
  requester.editReply.mock.mockImplementation(() => { throw new Error('edit failed'); });
  await handleStop(requester);
  assert.equal(sessions.size, 0);
  assert.equal(deps.processMinutes.mock.callCount(), 1);
  assert.equal(owner.channel.send.mock.calls[0].arguments[0], '# Biên bản');
});

for (const stage of ['worker', 'delivery']) {
  test(`${stage} failure preserves audio after closing the session`, async (t) => {
    const { handleStop, sessions, connection, deps, owner, begin } = await setup(t);
    const session = await begin();
    const fail = () => { throw new Error(`${stage} failed`); };
    if (stage === 'worker') deps.processMinutes.mock.mockImplementation(fail);
    else owner.channel.send.mock.mockImplementationOnce(fail);
    await handleStop(interaction(t));
    assert.equal(sessions.size, 0);
    assert.equal(connection.state.status, VoiceConnectionStatus.Destroyed);
    await access(path.join(session.sessionDir, 'audio.wav'));
    const calls = owner.channel.send.mock.calls;
    assert.ok(calls.at(-1).arguments[0].includes(session.sessionId));
  });
}

test('DELETE_AUDIO=false keeps the files after successful delivery', async (t) => {
  const { handleStop, begin } = await setup(t, { deleteAudio: false });
  const session = await begin();
  await handleStop(interaction(t));
  await access(path.join(session.sessionDir, 'audio.wav'));
});

test('an empty meeting skips the worker and removes its temporary folder', async (t) => {
  const { handleStop, recorder, deps, begin } = await setup(t);
  const session = await begin();
  recorder.stop.mock.mockImplementation(async () => ({ segments: [] }));
  await handleStop(interaction(t));
  assert.equal(deps.processMinutes.mock.callCount(), 0);
  await assert.rejects(access(session.sessionDir), { code: 'ENOENT' });
});

test('a new meeting can start during transcription and survives completion of the previous one', async (t) => {
  const { handleJoin, handleStop, sessions, connection, deps, begin } = await setup(t);
  const previous = await begin();
  const gate = Promise.withResolvers();
  const entered = Promise.withResolvers();
  t.after(() => gate.resolve('# Biên bản'));
  deps.processMinutes.mock.mockImplementation(() => { entered.resolve(); return gate.promise; });
  const stopping = handleStop(interaction(t));
  await entered.promise;
  assert.equal(connection.state.status, VoiceConnectionStatus.Destroyed);
  assert.equal(sessions.size, 0);
  const nextConnection = {
    state: { status: VoiceConnectionStatus.Ready },
    destroy: t.mock.fn(() => { nextConnection.state.status = VoiceConnectionStatus.Destroyed; }),
  };
  deps.join.mock.mockImplementation(() => nextConnection);
  await handleJoin(interaction(t, { userId: 'next-owner' }));
  const current = sessions.get('g');
  assert.equal(current.ownerId, 'next-owner');
  assert.notEqual(current.sessionId, previous.sessionId);
  gate.resolve('# Biên bản');
  await stopping;
  assert.equal(sessions.get('g'), current);
  assert.equal(current.state, 'recording');
  assert.equal(nextConnection.destroy.mock.callCount(), 0);
  await access(current.sessionDir);
  await assert.rejects(access(previous.sessionDir), { code: 'ENOENT' });
});

test('real recorder survives manifest write failure and /stop retry preserves its audio', async (t) => {
  const { config, sessions, connection, deps, owner } = await setup(t);
  const speaking = new EventEmitter();
  let stream;
  connection.receiver = {
    speaking,
    subscribe() {
      stream = new AudioReceiveStream({ end: { behavior: EndBehaviorType.Manual } });
      return stream;
    },
  };
  const { handleJoin, handleStop } = createSessionHandlers(config, sessions, {
    join: deps.join, waitForReady: deps.waitForReady, processMinutes: deps.processMinutes,
  });
  await handleJoin(owner);
  const session = sessions.get('g');
  const accept = interaction(t);
  accept.customId = `consent:accept:${session.sessionId}`;
  await handleConsent(accept, sessions);
  const encoder = new OpusScript(48000, 2, OpusScript.Application.VOIP);
  const packet = encoder.encode(Buffer.alloc(960 * 2 * 2), 960);
  encoder.delete();
  speaking.emit('start', 'owner');
  stream.push(packet);
  stream.push(null);
  const manifestPath = path.join(session.sessionDir, 'manifest.json');
  await mkdir(manifestPath);
  await handleStop(interaction(t));
  assert.equal(session.state, 'stop_failed');
  assert.equal(connection.state.status, VoiceConnectionStatus.Destroyed);
  assert.equal(deps.processMinutes.mock.callCount(), 0);
  assert.equal((await readdir(session.sessionDir)).filter((file) => file.endsWith('.wav')).length, 1);
  const blocked = interaction(t);
  await handleJoin(blocked);
  assert.equal(blocked.deferReply.mock.callCount(), 0);
  await rmdir(manifestPath);
  deps.processMinutes.mock.mockImplementation(async () => {
    const manifest = JSON.parse(await readFile(manifestPath, 'utf8'));
    assert.deepEqual(manifest.participants, { owner: 'owner' });
    assert.equal(manifest.segments.length, 1);
    const wav = await readFile(path.join(session.sessionDir, manifest.segments[0].file));
    assert.equal(wav.readUInt32LE(40), 3840);
    return '# Biên bản';
  });
  await handleStop(interaction(t));
  assert.equal(sessions.size, 0);
  assert.equal(connection.destroy.mock.callCount(), 1);
  assert.equal(deps.processMinutes.mock.callCount(), 1);
  await assert.rejects(access(session.sessionDir), { code: 'ENOENT' });
});
