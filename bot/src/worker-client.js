// Asks the Python worker to transcribe a finished session and write the minutes.
export async function requestMinutes(workerUrl, sessionId, fetchImpl = fetch) {
  const response = await fetchImpl(`${workerUrl}/sessions/${encodeURIComponent(sessionId)}/process`, {
    method: 'POST',
  });
  if (!response.ok) {
    throw new Error(`Worker returned ${response.status}: ${await response.text()}`);
  }
  const body = await response.json();
  return body.minutes_markdown;
}
