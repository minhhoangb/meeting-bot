import { SlashCommandBuilder } from 'discord.js';

export const commands = [
  new SlashCommandBuilder()
    .setName('join')
    .setDescription('Invite meeting-bot to your voice channel and start recording meeting minutes'),
  new SlashCommandBuilder()
    .setName('stop')
    .setDescription('Stop recording and generate meeting minutes'),
];
