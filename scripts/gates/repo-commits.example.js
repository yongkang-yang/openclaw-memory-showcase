const res = await exec({ command: "/opt/openclaw/.openclaw/scripts/repo-commits-gate your-name/your-repo", timeoutSeconds: 25 });
const text = String(res?.aggregated ?? res?.stdout ?? res?.output ?? '').trim();
const line = text.split('\n').filter((l) => l.trim().startsWith('{')).pop();
if (!line) throw new Error('gate produced no verdict: ' + text.slice(-300));
const verdict = JSON.parse(line);
return { fire: Boolean(verdict.fire), message: verdict.message || '' };
