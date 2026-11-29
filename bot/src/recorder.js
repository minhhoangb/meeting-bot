// Records each consenting speaker separately. Every burst of speech becomes one WAV
// segment named after the user and its start offset, so the worker can rebuild who
// said what and when without speaker diarization.
import { open, rm, writeFile } from 'node:fs/promises';
import path from 'node:path';
import { pipeline } from 'node:stream/promises';
import { EndBehaviorType } from '@discordjs/voice';
import prism from 'prism-media';
import { WAV_HEADER_BYTES, wavHeader } from './wav.js';

export const SAMPLE_RATE = 48000;
export const CHANNELS = 2;
const SILENCE_MS_BEFORE_SEGMENT_END = 1000;

export class SessionRecorder {
  #active = new Map(); // userId -> { opus, done }
  #segments = [];
  #files = new Map(); // userId -> all attempted files, including failed segments
  #discarding = new Map();

  constructor({ connection, sessionDir, isAllowed, now = Date.now }) {
    this.connection = connection;
    this.sessionDir = sessionDir;
    this.isAllowed = isAllowed;
    this.now = now;
    this.startedAt = now();
    this.onSpeakingStart = this.onSpeakingStart.bind(this);
  }

  start() {
    this.connection.receiver.speaking.on('start', this.onSpeakingStart);
  }

  onSpeakingStart(userId) {
    if (!this.isAllowed(userId) || this.#active.has(userId) || this.#discarding.has(userId)) return;
    const startMs = this.now() - this.startedAt;
    const file = `${userId}-${startMs}.wav`;
    if (!this.#files.has(userId)) this.#files.set(userId, new Set());
    this.#files.get(userId).add(file);
    const opus = this.connection.receiver.subscribe(userId, {
      end: { behavior: EndBehaviorType.AfterSilence, duration: SILENCE_MS_BEFORE_SEGMENT_END },
    });
    const done = this.#writeSegment(opus, path.join(this.sessionDir, file))
      .then((dataBytes) => {
        if (dataBytes > 0) this.#segments.push({ userId, file, startMs });
      })
      .catch((error) => console.error(`Segment ${file} failed:`, error))
      .finally(() => this.#active.delete(userId));
    this.#active.set(userId, { opus, done });
  }

  async #writeSegment(opus, filePath) {
    const decoder = new prism.opus.Decoder({ rate: SAMPLE_RATE, channels: CHANNELS, frameSize: 960 });
    let dataBytes = 0;
    try {
      // Attach the stream before opening the file: Discord can end it during that await.
      await pipeline(opus, decoder, async (source) => {
        const handle = await open(filePath, 'w');
        try {
          await handle.write(Buffer.alloc(WAV_HEADER_BYTES));
          for await (const pcm of source) {
            await handle.write(pcm);
            dataBytes += pcm.length;
          }
          await handle.write(wavHeader({ sampleRate: SAMPLE_RATE, channels: CHANNELS, dataBytes }), 0, WAV_HEADER_BYTES, 0);
        } finally {
          await handle.close();
        }
      });
    } catch (error) {
      await rm(filePath, { force: true });
      throw error;
    }
    if (dataBytes === 0) await rm(filePath, { force: true });
    return dataBytes;
  }

  /** Stops capturing a user who withdrew consent and deletes everything recorded from them. */
  discardUser(userId) {
    if (this.#discarding.has(userId)) return this.#discarding.get(userId);
    const done = this.#discardUser(userId).finally(() => this.#discarding.delete(userId));
    this.#discarding.set(userId, done);
    return done;
  }

  async #discardUser(userId) {
    const active = this.#active.get(userId);
    if (active) {
      active.opus.push(null);
      await active.done;
    }
    this.#segments = this.#segments.filter((segment) => segment.userId !== userId);
    const files = this.#files.get(userId) ?? new Set();
    for (const file of files) {
      await rm(path.join(this.sessionDir, file), { force: true });
      files.delete(file);
    }
    this.#files.delete(userId);
  }

  /** Ends all open segments and writes manifest.json for the worker. */
  async stop({ sessionId, guildId, channelId, participants }) {
    this.connection.receiver.speaking.off('start', this.onSpeakingStart);
    for (const { opus } of this.#active.values()) opus.push(null);
    await Promise.all([...this.#active.values()].map(({ done }) => done));
    await Promise.all(this.#discarding.values());
    const manifest = buildManifest({
      sessionId,
      guildId,
      channelId,
      startedAt: new Date(this.startedAt).toISOString(),
      participants,
      segments: this.#segments.filter((segment) => this.isAllowed(segment.userId)),
    });
    await writeFile(path.join(this.sessionDir, 'manifest.json'), JSON.stringify(manifest, null, 2));
    return manifest;
  }
}

export function buildManifest({ sessionId, guildId, channelId, startedAt, participants, segments }) {
  return {
    sessionId,
    guildId,
    channelId,
    startedAt,
    sampleRate: SAMPLE_RATE,
    channels: CHANNELS,
    participants,
    segments: [...segments].sort((a, b) => a.startMs - b.startMs),
  };
}
