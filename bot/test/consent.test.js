import assert from 'node:assert/strict';
import { test } from 'node:test';
import { MessageFlags } from 'discord.js';
import { ConsentRegistry, createConsentButtons, disableConsentButtons, handleConsent } from '../src/consent.js';

const sessionId = '1764900000000-a1b2c3';

function setup(t, customId) {
  const consent = new ConsentRegistry();
  const discardUser = t.mock.fn(async () => {});
  const session = { sessionId, state: 'recording', consent, recorder: { discardUser } };
  const sessions = new Map([['g', session]]);
  const interaction = {
    guildId: 'g', customId,
    user: { id: '1', username: 'an' }, member: { displayName: 'An' },
    reply: t.mock.fn(async () => {}),
    deferReply: t.mock.fn(async () => {}),
    editReply: t.mock.fn(async () => {}),
  };
  return { session, sessions, interaction, consent, discardUser };
}

test('accepting the current session records consent and display name', async (t) => {
  const { sessions, interaction, consent, discardUser } = setup(t, `consent:accept:${sessionId}`);
  await handleConsent(interaction, sessions);
  assert.deepEqual(consent.participants(), { 1: 'An' });
  assert.equal(discardUser.mock.callCount(), 0);
  assert.equal(interaction.reply.mock.calls[0].arguments[0].flags, MessageFlags.Ephemeral);
});

test('withdrawal revokes consent before deletion and acknowledges only after deletion', async (t) => {
  const { session, sessions, interaction, consent } = setup(t, `consent:withdraw:${sessionId}`);
  consent.accept('1', 'An');
  let finishDeletion;
  session.recorder.discardUser = t.mock.fn((userId) => {
    assert.equal(userId, '1');
    assert.equal(consent.has(userId), false);
    return new Promise((resolve) => { finishDeletion = resolve; });
  });
  const pending = handleConsent(interaction, sessions);
  assert.equal(interaction.reply.mock.callCount(), 0);
  assert.equal(interaction.deferReply.mock.callCount(), 1);
  assert.equal(interaction.deferReply.mock.calls[0].arguments[0].flags, MessageFlags.Ephemeral);
  assert.equal(interaction.editReply.mock.callCount(), 0);
  finishDeletion();
  await pending;
  assert.equal(interaction.editReply.mock.callCount(), 1);
});

for (const customId of [
  'consent:accept:1764900000000-ffffff',
  'consent:withdraw:1764900000000-ffffff',
  'consent:accept',
  'consent:withdraw',
  `consent:unknown:${sessionId}`,
  `consent:accept:${sessionId}:extra`,
]) {
  test(`stale or invalid button cannot change the current session: ${customId}`, async (t) => {
    const { sessions, interaction, consent, discardUser } = setup(t, customId);
    consent.accept('1', 'An');
    await handleConsent(interaction, sessions);
    assert.deepEqual(consent.participants(), { 1: 'An' });
    assert.equal(discardUser.mock.callCount(), 0);
    assert.match(interaction.reply.mock.calls[0].arguments[0].content, /không thuộc cuộc họp/);
    consent.withdraw('1');
    await handleConsent(interaction, sessions);
    assert.equal(consent.has('1'), false);
  });
}

test('buttons cannot affect another guild or an ended meeting', async (t) => {
  const { sessions, interaction, consent, discardUser } = setup(t, `consent:accept:${sessionId}`);
  interaction.guildId = 'another-guild';
  await handleConsent(interaction, sessions);
  interaction.guildId = 'g';
  sessions.clear();
  await handleConsent(interaction, sessions);
  assert.equal(consent.has('1'), false);
  assert.equal(discardUser.mock.callCount(), 0);
});

test('failed deletion never reports successful withdrawal', async (t) => {
  const { session, sessions, interaction, consent } = setup(t, `consent:withdraw:${sessionId}`);
  consent.accept('1', 'An');
  session.recorder.discardUser = async () => { throw new Error('disk error'); };
  await assert.rejects(handleConsent(interaction, sessions), /disk error/);
  assert.equal(consent.has('1'), false);
  assert.equal(interaction.reply.mock.callCount(), 0);
  assert.equal(interaction.editReply.mock.callCount(), 0);
});

for (const state of ['joining', 'stopping', 'stop_failed']) {
  test(`consent is blocked while a session is ${state}`, async (t) => {
    const { session, sessions, interaction, consent, discardUser } = setup(t, `consent:accept:${sessionId}`);
    session.state = state;
    await handleConsent(interaction, sessions);
    assert.equal(consent.has('1'), false);
    interaction.customId = `consent:withdraw:${sessionId}`;
    consent.accept('1', 'An');
    await handleConsent(interaction, sessions);
    assert.equal(consent.has('1'), true);
    assert.equal(discardUser.mock.callCount(), 0);
  });
}

test('withdrawal still deletes audio when the Discord acknowledgement fails', async (t) => {
  const { sessions, interaction, consent, discardUser } = setup(t, `consent:withdraw:${sessionId}`);
  consent.accept('1', 'An');
  interaction.deferReply = async () => { throw new Error('Discord unavailable'); };
  await assert.rejects(handleConsent(interaction, sessions), /Discord unavailable/);
  assert.equal(consent.has('1'), false);
  assert.equal(discardUser.mock.callCount(), 1);
  assert.equal(interaction.editReply.mock.callCount(), 0);
});

test('ending a meeting disables both buttons in its original message', async (t) => {
  const { session } = setup(t, '');
  const buttons = createConsentButtons(sessionId).toJSON().components;
  assert.deepEqual(buttons.map((button) => button.custom_id), [
    `consent:accept:${sessionId}`, `consent:withdraw:${sessionId}`,
  ]);
  assert.ok(buttons.every((button) => button.disabled === false));
  session.consentMessage = { edit: t.mock.fn(async () => {}) };
  await disableConsentButtons(session);
  const disabled = session.consentMessage.edit.mock.calls[0].arguments[0].components[0].toJSON().components;
  assert.ok(disabled.every((button) => button.disabled));
  assert.deepEqual(disabled.map((button) => button.custom_id), buttons.map((button) => button.custom_id));
});
