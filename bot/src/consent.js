import { ActionRowBuilder, ButtonBuilder, ButtonStyle, MessageFlags } from 'discord.js';

export function createConsentButtons(sessionId, disabled = false) {
  return new ActionRowBuilder().addComponents(
    new ButtonBuilder().setCustomId(`consent:accept:${sessionId}`).setLabel('Đồng ý ghi âm')
      .setStyle(ButtonStyle.Success).setDisabled(disabled),
    new ButtonBuilder().setCustomId(`consent:withdraw:${sessionId}`).setLabel('Rút lại')
      .setStyle(ButtonStyle.Secondary).setDisabled(disabled),
  );
}

export async function disableConsentButtons(session) {
  if (session.consentMessage) {
    await session.consentMessage.edit({ components: [createConsentButtons(session.sessionId, true)] });
  }
}

export async function handleConsent(interaction, sessions) {
  const session = sessions.get(interaction.guildId);
  if (!session) {
    return interaction.reply({ content: 'Hiện không có cuộc họp nào đang ghi.', flags: MessageFlags.Ephemeral });
  }
  const accept = interaction.customId === `consent:accept:${session.sessionId}`;
  const withdraw = interaction.customId === `consent:withdraw:${session.sessionId}`;
  if (!accept && !withdraw) {
    return interaction.reply({ content: 'Nút này không thuộc cuộc họp đang ghi. Hãy dùng thông báo của cuộc họp hiện tại.', flags: MessageFlags.Ephemeral });
  }
  if (session.state !== 'recording') {
    return interaction.reply({ content: 'Phiên chưa sẵn sàng ghi hoặc đã dừng ghi âm.', flags: MessageFlags.Ephemeral });
  }
  if (accept) {
    session.consent.accept(interaction.user.id, interaction.member?.displayName ?? interaction.user.username);
    return interaction.reply({ content: 'Đã ghi nhận: giọng của bạn sẽ được ghi.', flags: MessageFlags.Ephemeral });
  }
  session.consent.withdraw(interaction.user.id);
  const deletion = session.recorder.discardUser(interaction.user.id);
  await Promise.all([deletion, interaction.deferReply({ flags: MessageFlags.Ephemeral })]);
  return interaction.editReply({ content: 'Đã dừng ghi và xóa phần ghi âm của bạn.' });
}

// Who agreed to be recorded in the current session. Only these users' audio is captured.
export class ConsentRegistry {
  #names = new Map();

  accept(userId, displayName) {
    this.#names.set(userId, displayName);
  }

  withdraw(userId) {
    return this.#names.delete(userId);
  }

  has(userId) {
    return this.#names.has(userId);
  }

  participants() {
    return Object.fromEntries(this.#names);
  }
}
