// Registers the slash commands in one server (guild commands appear instantly).
import { REST, Routes } from 'discord.js';
import { commands } from './commands.js';
import { loadConfig } from './config.js';

const config = loadConfig();
const rest = new REST().setToken(config.token);
await rest.put(Routes.applicationGuildCommands(config.clientId, config.guildId), {
  body: commands.map((command) => command.toJSON()),
});
console.log(`Registered ${commands.length} commands in guild ${config.guildId}`);
