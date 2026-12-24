const W = 168, H = 64;
const NODES = {
  sdk: [24, 60, 'Node SDK', 'init, capture, middleware', 'The Node SDK batches errors and sends them without blocking. It never crashes the app it sits in.'],
  gateway: [264, 60, 'Telemetry gateway', 'Go', 'The gateway checks the project key, redacts secrets, fingerprints each event and writes it to Postgres.'],
  incidents: [744, 60, 'Incident engine', 'Go', 'The incident engine groups events by fingerprint, opens and resolves incidents, and alerts Slack.'],
  db: [504, 180, 'Postgres 16', 'events, queue, search', 'Postgres stores events and incidents, queues tasks with SKIP LOCKED, and serves full-text search over your docs.'],
  you: [24, 300, 'GitHub, Slack, CLI', 'where you ask', 'Tasks start from a GitHub comment, a Slack command or the CLI. Only allowlisted users are accepted.'],
  api: [264, 300, 'API and copilot', 'Python, FastAPI', 'The API verifies signatures, drops duplicate deliveries, queues tasks and answers read-only copilot questions.'],
  orch: [744, 300, 'Orchestrator', 'single or swarm', 'The orchestrator takes a task from the queue, picks one agent or a swarm, and runs at most four agents at a time.'],
  pr: [264, 440, 'Pull request', 'telemetryops/ branch', 'The result is a branch and a pull request. Merging stays with you.'],
  pub: [504, 440, 'Publisher', 'outside the sandbox', 'The publisher scans the diff for secrets, runs no repo code, and pushes with a token scoped to one repo.'],
  box: [744, 440, 'Sandbox', 'Docker, one per agent', 'Each agent works in its own container. It can reach the LLM proxy and the package registries, and nothing else.'],
  llm: [952, 440, 'LLM proxy', 'holds the model key', 'The proxy adds the model key to each request and enforces the budget for the task.'],
};
const EDGES = [
  ['sdk', 'gateway', 'M192 92H260'],
  ['gateway', 'db', 'M432 92H460a8 8 0 0 1 8 8V188a8 8 0 0 0 8 8H500'],
  ['incidents', 'db', 'M744 92H716a8 8 0 0 0-8 8V188a8 8 0 0 1-8 8H676'],
  ['you', 'api', 'M192 332H260'],
  ['api', 'db', 'M432 332H460a8 8 0 0 0 8-8V236a8 8 0 0 1 8-8H500'],
  ['db', 'orch', 'M672 228H700a8 8 0 0 1 8 8V324a8 8 0 0 0 8 8H740'],
  ['orch', 'box', 'M828 364V436'],
  ['box', 'llm', 'M912 472H948'],
  ['box', 'pub', 'M744 472H676'],
  ['pub', 'pr', 'M504 472H436'],
];

export function mountMap(root, text) {
  const idle = text.textContent;
  root.innerHTML = `<svg viewBox="0 0 1144 528" role="group" aria-labelledby="map-title map-desc">
    <title id="map-title">TelemetryOps system map</title>
    <desc id="map-desc">Errors flow from the Node SDK through the gateway into Postgres. Tasks flow from GitHub, Slack and the CLI through the API into Postgres, then to the orchestrator, a sandbox and the publisher, which opens a pull request.</desc>
    <defs><marker id="tip" viewBox="0 0 8 8" refX="6" refY="4" markerWidth="8" markerHeight="8" markerUnits="userSpaceOnUse" orient="auto"><path d="M1 1l5 3-5 3"/></marker></defs>
    ${EDGES.map(([a, b, d], i) => `<g class="edge" data-a="${a}" data-b="${b}"><path d="${d}" marker-end="url(#tip)"/><path class="packet" pathLength="100" style="--i:${i}" d="${d}"/></g>`).join('')}
    ${Object.entries(NODES).map(([id, [x, y, name, sub]]) => `<g class="node${id === 'db' ? ' focal' : ''}" data-id="${id}" tabindex="0" role="button" aria-label="${name}, ${sub}"><rect x="${x}" y="${y}" width="${W}" height="${H}" rx="10"/><text x="${x + 16}" y="${y + 28}">${name}</text><text class="sub" x="${x + 16}" y="${y + 47}">${sub}</text></g>`).join('')}
  </svg>`;
  const svg = root.firstElementChild;
  const nodes = [...svg.querySelectorAll('.node')], edges = [...svg.querySelectorAll('.edge')];
  let pinned = null;
  const show = (id) => {
    svg.classList.toggle('tracing', !!id);
    const near = new Set([id]);
    edges.forEach((e) => {
      const on = e.dataset.a === id || e.dataset.b === id;
      e.classList.toggle('on', on);
      if (on) near.add(e.dataset.a).add(e.dataset.b);
    });
    nodes.forEach((n) => { n.classList.toggle('on', n.dataset.id === id); n.classList.toggle('near', near.has(n.dataset.id)); });
    text.textContent = id ? NODES[id][4] : idle;
  };
  nodes.forEach((n) => {
    const { id } = n.dataset;
    const pin = () => { pinned = pinned === id ? null : id; show(pinned); };
    n.addEventListener('pointerenter', (e) => e.pointerType === 'mouse' && show(id));
    n.addEventListener('pointerleave', (e) => e.pointerType === 'mouse' && show(pinned));
    n.addEventListener('focus', () => n.matches(':focus-visible') && show(id));
    n.addEventListener('blur', () => show(pinned));
    n.addEventListener('click', pin);
    n.addEventListener('keydown', (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); pin(); } });
  });
}
