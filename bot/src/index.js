import { Client, Events, GatewayIntentBits, MessageFlags } from 'discord.js';
import { loadConfig } from './config.js';
import { handleConsent } from './consent.js';
import { createSessionHandlers } from './sessions.js';

const config = loadConfig();
const client = new Client({ intents: [GatewayIntentBits.Guilds, GatewayIntentBits.GuildVoiceStates] });
const sessions = new Map(); // guildId -> session
const { handleJoin, handleStop } = createSessionHandlers(config, sessions);

client.on(Events.InteractionCreate, async (interaction) => {
  try {
    if (interaction.isChatInputCommand() && interaction.commandName === 'join') await handleJoin(interaction);
    else if (interaction.isChatInputCommand() && interaction.commandName === 'stop') await handleStop(interaction);
    else if (interaction.isButton() && interaction.customId.startsWith('consent:')) await handleConsent(interaction, sessions);
  } catch (error) {
    console.error(error);
    const content = 'An error occurred. Please try again later.';
    if (interaction.deferred && !interaction.replied) {
      await interaction.editReply({ content, components: [] }).catch(() => {});
    } else if (interaction.replied) {
      await interaction.followUp({ content, flags: MessageFlags.Ephemeral }).catch(() => {});
    } else if (interaction.isRepliable()) {
      await interaction.reply({ content, flags: MessageFlags.Ephemeral }).catch(() => {});
    }
  }
});

client.once(Events.ClientReady, (ready) => console.log(`Logged in as ${ready.user.tag}`));
await client.login(config.token);
