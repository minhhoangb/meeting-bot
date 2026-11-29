import { randomBytes } from 'node:crypto';
import { mkdir, rm } from 'node:fs/promises';
import path from 'node:path';
import { MessageFlags, PermissionFlagsBits } from 'discord.js';
import { entersState, joinVoiceChannel, VoiceConnectionStatus } from '@discordjs/voice';
import { ConsentRegistry, createConsentButtons, disableConsentButtons } from './consent.js';
import { splitMessage } from './messages.js';
import { SessionRecorder } from './recorder.js';
import { requestMinutes } from './worker-client.js';

export function createSessionHandlers(config, sessions, {
  join = joinVoiceChannel,
  waitForReady = (connection) => entersState(connection, VoiceConnectionStatus.Ready, 20_000),
  createRecorder = (options) => new SessionRecorder(options),
  processMinutes = requestMinutes,
} = {}) {
  function destroyConnection(session) {
    if (session.connection && session.connection.state.status !== VoiceConnectionStatus.Destroyed) {
      session.connection.destroy();
    }
  }

  async function disableButtons(session) {
    try {
      await disableConsentButtons(session);
    } catch (error) {
      console.error(`Session ${session.sessionId}: could not disable consent buttons:`, error);
    }
  }

  function stopRecording(session, guildId) {
    return session.recorder?.stop({
      sessionId: session.sessionId,
      guildId,
      channelId: session.voiceChannelId,
      participants: session.consent?.participants() ?? {},
    }) ?? Promise.resolve({ segments: [] });
  }

  async function handleJoin(interaction) {
    const voiceChannel = interaction.member?.voice?.channel;
    if (!interaction.guildId || !interaction.guild || !voiceChannel) {
      return interaction.reply({ content: 'Bạn cần vào một kênh voice trong server trước.', flags: MessageFlags.Ephemeral });
    }
    if (sessions.has(interaction.guildId)) {
      return interaction.reply({ content: 'meeting-bot đang kết nối, ghi âm hoặc đóng một phiên trong server này.', flags: MessageFlags.Ephemeral });
    }

    const sessionId = `${Date.now()}-${randomBytes(3).toString('hex')}`;
    const session = {
      sessionId,
      sessionDir: path.join(config.dataDir, 'sessions', sessionId),
      ownerId: interaction.user.id,
      state: 'joining',
      voiceChannelId: voiceChannel.id,
      textChannel: interaction.channel,
    };
    // Reserve the guild before the first await, including the Discord acknowledgement.
    sessions.set(interaction.guildId, session);
    try {
      await interaction.deferReply();
      await mkdir(session.sessionDir, { recursive: true });
      session.connection = join({
        channelId: voiceChannel.id,
        guildId: interaction.guildId,
        adapterCreator: interaction.guild.voiceAdapterCreator,
        selfDeaf: false,
        selfMute: true,
      });
      await waitForReady(session.connection);
      session.consent = new ConsentRegistry();
      session.recorder = createRecorder({
        connection: session.connection,
        sessionDir: session.sessionDir,
        isAllowed: (userId) => session.consent.has(userId),
      });
      session.consentMessage = await interaction.editReply({
        content:
          `🔴 **meeting-bot đã vào ${voiceChannel.name} và sẽ ghi âm để làm biên bản.**\n` +
          'Chỉ người bấm "Đồng ý ghi âm" mới được ghi; ai không bấm sẽ không có trong biên bản. ' +
          'Trong khi phiên đang ghi, bấm "Rút lại" để dừng và xóa phần đã ghi của bạn. File ghi âm bị xóa sau khi có biên bản.',
        components: [createConsentButtons(sessionId)],
      });
      session.recorder.start();
      session.state = 'recording';
    } catch (error) {
      session.state = 'stopping';
      try {
        await stopRecording(session, interaction.guildId);
      } catch (cleanupError) {
        console.error(`Session ${sessionId}: recorder cleanup failed:`, cleanupError);
      }
      try {
        destroyConnection(session);
      } catch (cleanupError) {
        await disableButtons(session);
        session.state = 'stop_failed';
        console.error(`Session ${sessionId}: connection cleanup failed; retry /stop:`, cleanupError);
        throw error;
      }
      await disableButtons(session);
      sessions.delete(interaction.guildId);
      // Consent is blocked throughout joining, so this folder has no meeting audio to recover.
      await rm(session.sessionDir, { recursive: true, force: true }).catch((cleanupError) => {
        console.error(`Session ${sessionId}: could not remove incomplete session:`, cleanupError);
      });
      throw error;
    }
  }

  async function handleStop(interaction) {
    const session = sessions.get(interaction.guildId);
    if (!session) {
      return interaction.reply({ content: 'Hiện không có cuộc họp nào đang ghi.', flags: MessageFlags.Ephemeral });
    }
    if (interaction.user.id !== session.ownerId && !interaction.memberPermissions?.has(PermissionFlagsBits.ManageGuild)) {
      return interaction.reply({ content: 'Chỉ người mở phiên hoặc người có quyền Quản lý server mới được dừng cuộc họp.', flags: MessageFlags.Ephemeral });
    }
    if (session.state === 'joining' || session.state === 'stopping') {
      return interaction.reply({ content: 'Phiên đang kết nối hoặc đang đóng. Vui lòng chờ rồi thử lại.', flags: MessageFlags.Ephemeral });
    }

    const previousState = session.state;
    session.state = 'stopping';
    try {
      await interaction.deferReply();
    } catch (error) {
      session.state = previousState;
      throw error;
    }

    let manifest;
    try {
      try {
        manifest = await stopRecording(session, interaction.guildId);
      } finally {
        destroyConnection(session);
      }
    } catch (error) {
      session.state = 'stop_failed';
      console.error(`Session ${session.sessionId}: could not finalize recording:`, error);
      await interaction.editReply({
        content: `Chưa đóng xong phiên \`${session.sessionId}\`. Dữ liệu được giữ lại; người mở phiên hoặc quản lý server có thể dùng /stop để thử lại.`,
      });
      return;
    } finally {
      await disableButtons(session);
    }
    sessions.delete(interaction.guildId);
    try {
      await interaction.editReply({ content: '⏹️ Đã dừng ghi âm. Đang làm biên bản, có thể mất vài phút…' });
    } catch (error) {
      console.error(`Session ${session.sessionId}: could not update stop response:`, error);
    }

    if (manifest.segments.length === 0) {
      await rm(session.sessionDir, { recursive: true, force: true });
      return session.textChannel.send('Không ghi được đoạn nói nào (chưa ai bấm "Đồng ý ghi âm"?).');
    }

    try {
      // Transcription can outlast the interaction's token; results go to the original channel.
      const minutes = await processMinutes(config.workerUrl, session.sessionId);
      for (const chunk of splitMessage(minutes)) await session.textChannel.send(chunk);
    } catch (error) {
      console.error(`Session ${session.sessionId}:`, error);
      await session.textChannel.send(
        `Không tạo hoặc gửi được biên bản. File ghi âm vẫn giữ ở phiên \`${session.sessionId}\` để thử lại; xóa thư mục đó nếu không cần nữa.`,
      );
      return;
    }
    if (config.deleteAudio) {
      await rm(session.sessionDir, { recursive: true, force: true }).catch(async (error) => {
        console.error(`Session ${session.sessionId}: could not delete audio:`, error);
        await session.textChannel.send(`Biên bản đã được gửi nhưng chưa xóa được audio của phiên \`${session.sessionId}\`. Người vận hành cần xóa thủ công.`);
      });
    }
  }

  return { handleJoin, handleStop };
}
