import { SlashCommandBuilder } from 'discord.js';

export const commands = [
  new SlashCommandBuilder()
    .setName('join')
    .setDescription('Mời meeting-bot vào kênh voice bạn đang ở và bắt đầu ghi biên bản'),
  new SlashCommandBuilder()
    .setName('stop')
    .setDescription('Kết thúc ghi âm và tạo biên bản cuộc họp'),
];
