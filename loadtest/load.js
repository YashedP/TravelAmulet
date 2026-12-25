// One step of a load test: a steady rate for a while. run.sh calls it once for each step.
//
//   MIX=reads  place pages, featured places, and recent changes, from the API
//   MIX=asks   questions, from the AI service, as the API would send them
//   MIX=warm   each of the questions once, one at a time, so that the climates of their places are
//              stored. Otherwise the test measures how fast Open-Meteo answers
//   MIX=visit  a visitor's questions through the API, one at a time (the limit allows ten)
//   MIX=new    the same with eight questions that no other mix asks: most of their places have no
//              stored climate the first time. The second time they have one
//
// An open model: requests start at the given rate whether or not the earlier ones are done. With
// a fixed number of patient users, a slow server would be asked less and look better than it is.
import http from 'k6/http';
import { check } from 'k6';
import { SharedArray } from 'k6/data';

const mix = __ENV.MIX;
const rate = Number(__ENV.RATE);
const base = __ENV.BASE;
const seconds = Number(__ENV.SECONDS || 75);

// Only questions that search may be tuned on. The held-out ones stay unseen. Twelve, because a new
// place costs a call to Open-Meteo, and there are few of those in a day.
const visit = mix === 'visit' || mix === 'new';
const questions = new SharedArray('questions', () =>
  open('../evals/questions.jsonl').trim().split('\n').map(JSON.parse)
    .filter((q) => q.split === 'dev').map((q) => q.question).filter((q, i) => i % 8 === (mix === 'new' ? 5 : 0))
    .slice(0, mix === 'new' ? 8 : 12));

// Featured places: their climates are stored, so no outside service is asked.
const places = ['ilulissat', 'reykjavik', 'london', 'lisbon', 'marrakech', 'dubai', 'nairobi',
  'cape-town', 'kathmandu', 'bangkok', 'tokyo', 'sydney', 'buenos-aires', 'mexico-city'];

const toAi = mix === 'asks' || mix === 'warm';

const steady = {
  executor: 'constant-arrival-rate',
  rate,
  timeUnit: mix === 'asks' ? '1m' : '1s',
  duration: `${seconds}s`,
  preAllocatedVUs: mix === 'asks' ? 20 : 50,
  maxVUs: mix === 'asks' ? 80 : 200,
  gracefulStop: '30s',
};
const oneByOne = {
  executor: 'per-vu-iterations', vus: 1, iterations: mix === 'warm' ? 12 : 8, maxDuration: '3m',
};

export const options = {
  scenarios: { step: visit || mix === 'warm' ? oneByOne : steady },
  summaryTrendStats: ['med', 'p(95)', 'p(99)', 'max'],
  noConnectionReuse: false,
};

const json = { 'content-type': 'application/json' };

function read() {
  const dice = Math.random();
  const path = dice < 0.5 ? `/v1/places/${places[Math.floor(Math.random() * places.length)]}`
    : dice < 0.75 ? '/v1/places/featured' : '/v1/changes';
  const reply = http.get(base + path, { tags: { name: path.startsWith('/v1/places/f') || path === '/v1/changes' ? path : '/v1/places/{id}' }, timeout: '20s' });
  check(reply, { ok: (r) => r.status === 200 });
}

function ask(url, headers) {
  const pick = mix === 'warm' || mix === 'new' ? __ITER : Math.floor(Math.random() * questions.length);
  const body = { question: questions[pick] };
  if (toAi) body.write = false;
  const reply = http.post(url, JSON.stringify(body), { headers: { ...json, ...headers }, timeout: '60s' });
  // A stream that broke has status 200 too, so the last event decides. Without a model "done" follows
  // the places at once, so the time of the whole reply is the time to the places.
  check(reply, { ok: (r) => r.status === 200 && r.body.includes('event: done') });
}

// Cookies are set by hand, because the session's cookie is only sent over HTTPS, and this goes
// through a port-forward.
export function setup() {
  if (!visit) return {};
  const reply = http.get(`${base}/v1/session`);
  const cookies = Object.entries(reply.cookies).map(([name, all]) => `${name}=${all[0].value}`).join('; ');
  return { 'X-CSRF-Token': reply.json('csrf_token'), Cookie: cookies, Origin: __ENV.ORIGIN || '' };
}

export default function (headers) {
  if (mix === 'reads') read();
  else ask(base + (toAi ? '/v3/answers' : '/v1/answers'), headers); // the internal path, docs/internal-api.md
}

export function handleSummary(data) {
  const time = data.metrics.http_req_duration.values;
  const checks = data.metrics.checks ? data.metrics.checks.values : { passes: 0, fails: 0 };
  const line = {
    mix,
    rate,
    unit: mix === 'asks' ? 'per minute' : 'per second',
    sent: checks.passes + checks.fails,
    failed: checks.fails,
    not_started: data.metrics.dropped_iterations ? data.metrics.dropped_iterations.values.count : 0,
    p50_ms: Math.round(time.med),
    p95_ms: Math.round(time['p(95)']),
    p99_ms: Math.round(time['p(99)']),
    max_ms: Math.round(time.max),
  };
  return { stdout: `${JSON.stringify(line)}\n` };
}
