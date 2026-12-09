// Reporter for `node --test`: one JSON line per event evc reads (evc/langs.py, JS.parse_tests).
export default async function* evcReporter(source) {
  for await (const ev of source) {
    if (ev.type !== 'test:start' && ev.type !== 'test:pass' && ev.type !== 'test:fail') continue;
    const d = ev.data || {};
    yield JSON.stringify({
      type: ev.type, name: d.name, file: d.file, nesting: d.nesting,
      kind: d.details && d.details.type, skip: d.skip !== undefined || d.todo !== undefined,
    }) + '\n';
  }
}
