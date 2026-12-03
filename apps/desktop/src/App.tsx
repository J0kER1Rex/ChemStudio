import { useState, useSyncExternalStore } from 'react';
import { Editor } from 'ketcher-react';
// Indigo WASM as a separate file (not a base64 string in the bundle); no Indigo image renderer:
// publication output comes from the ChemStudio pipeline.
import { StandaloneStructServiceProvider } from 'ketcher-standalone/dist/binaryWasmNoRender';
import type { Ketcher, StructServiceProvider } from 'ketcher-core';
import { actions, attachKetcher, getState, subscribe, type CoreError, type Describe } from './store';

const structServiceProvider = new StandaloneStructServiceProvider() as unknown as StructServiceProvider;
const fmt = (x: number, digits: number) => (Number.isFinite(x) ? x.toFixed(digits) : '—');
const quiet = (p: Promise<unknown>) => void p.catch(() => undefined); // failures are shown in the status bar

function Toolbar() {
  const s = useSyncExternalStore(subscribe, getState);
  const [smiles, setSmiles] = useState('');
  const open = !!s.doc;
  return (
    <header className="toolbar">
      <button onClick={() => quiet(actions.newProject())}>New</button>
      <button onClick={() => quiet(actions.openProject())}>Open</button>
      <button disabled={!open} onClick={() => quiet(actions.saveAs())}>Save As</button>
      <button disabled={!s.selected && !s.reaction} onClick={() => quiet(actions.exportImage())}>Export…</button>
      <span className="sep" />
      <button disabled={!open} onClick={() => quiet(actions.importFile())}>Import file</button>
      <input
        placeholder="SMILES"
        value={smiles}
        disabled={!open}
        onChange={(e) => setSmiles(e.target.value)}
        onKeyDown={(e) => e.key === 'Enter' && smiles && quiet(actions.importText(smiles).then(() => setSmiles('')))}
      />
      <span className="sep" />
      <button disabled={!s.dirty || s.busy} onClick={() => quiet(actions.commit())}>Commit edit</button>
      <button disabled={!s.undo.length || s.busy || s.dirty} onClick={() => quiet(actions.undo())}>Undo</button>
      <button disabled={!s.redo.length || s.busy || s.dirty} onClick={() => quiet(actions.redo())}>Redo</button>
      <button disabled={!s.dirty} onClick={() => quiet(actions.validateDraft())}>Check edit</button>
      <span className="sep" />
      <label>
        Style{' '}
        <select disabled={!open} value={s.doc?.style_id ?? ''} onChange={(e) => quiet(actions.setStyle(e.target.value))}>
          {s.styles.map((st) => (
            <option key={st.id} value={st.id}>
              {st.name}
            </option>
          ))}
        </select>
      </label>
      <span className="doc">
        {s.doc ? `${s.doc.path.replace(/^\\\\\?\\/, '')} · rev ${s.doc.revision}${s.dirty ? ' · unsaved edit' : ''}` : 'No document'}
      </span>
    </header>
  );
}

function ConflictBanner() {
  const s = useSyncExternalStore(subscribe, getState);
  if (!s.conflict) return null;
  return (
    <div className="banner">
      The file on disk is at revision {s.conflict.disk_revision}; this window has an unsaved edit based on revision{' '}
      {s.doc?.revision}. Nothing has been overwritten.
      <button onClick={() => quiet(actions.saveAs())}>Save edit as…</button>
      <button onClick={() => quiet(actions.reload())}>Reload (discard edit)</button>
      <button onClick={() => actions.keepDraft()}>Keep editing</button>
    </div>
  );
}

function MoleculeList() {
  const s = useSyncExternalStore(subscribe, getState);
  return (
    <nav className="list">
      {s.doc?.molecules.map((m, i) => (
        <button key={m.id} className={m.id === s.selected && !s.reaction ? 'sel' : ''} onClick={() => quiet(actions.select(m.id))}>
          <b>{m.name || `#${i + 1}`}</b>
          <small>
            {m.atoms} atoms · graph rev {m.graph_revision}
            {m.conformers ? ' · 3D' : ''}
            {m.id === s.selected && s.dirty ? ' · edited' : ''}
          </small>
        </button>
      ))}
      {!!s.doc?.reactions.length && <h5>Reactions</h5>}
      {s.doc?.reactions.map((r, i) => (
        <button key={r.id} className={r.id === s.reaction ? 'sel' : ''} onClick={() => quiet(actions.selectReaction(r.id))}>
          <b>{r.name || `Reaction ${i + 1}`}</b>
          <small>
            {r.reactants} → {r.products}
            {r.agents ? ` · ${r.agents} agent(s)` : ''}
          </small>
        </button>
      ))}
    </nav>
  );
}

function DescribeTable({ d }: { d: Describe | CoreError | null }) {
  if (!d) return null;
  if ('code' in d) return <p className="err">{d.message}</p>;
  const rows: [string, string][] = [
    ['Formula', d.formula],
    ['MW', fmt(d.mw, 3)],
    ['Exact mass', fmt(d.exact_mass, 5)],
    ['LogP', fmt(d.logp, 2)],
    ['TPSA', fmt(d.tpsa, 2)],
    ['HBD / HBA', `${d.hbd} / ${d.hba}`],
  ];
  return (
    <table>
      <tbody>
        {rows.map(([k, v]) => (
          <tr key={k}>
            <th>{k}</th>
            <td>{v}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

const svgSrc = (svg: string) => `data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg)}`;
const lines = (text: string) => text.split('\n').map((l) => l.trim()).filter(Boolean);

function Conditions() {
  const s = useSyncExternalStore(subscribe, getState);
  const r = s.doc?.reactions.find((x) => x.id === s.reaction);
  const [above, setAbove] = useState('');
  const [below, setBelow] = useState('');
  const [shown, setShown] = useState<string | null>(null);
  if (!r) return null;
  if (shown !== r.id) {
    setShown(r.id);
    setAbove(r.conditions.above.join('\n'));
    setBelow(r.conditions.below.join('\n'));
  }
  return (
    <div className="conditions">
      <label>
        Above the arrow
        <textarea rows={2} value={above} onChange={(e) => setAbove(e.target.value)} />
      </label>
      <label>
        Below the arrow
        <textarea rows={2} value={below} onChange={(e) => setBelow(e.target.value)} />
      </label>
      <button onClick={() => quiet(actions.setConditions(r.id, lines(above), lines(below)))}>Apply conditions</button>
    </div>
  );
}

function PagePanel() {
  const s = useSyncExternalStore(subscribe, getState);
  const [text, setText] = useState('');
  const [icon, setIcon] = useState('chemistry/OpenClipart/round-bottomed-flask-1-100ml.svg');
  const p = s.pagePreview;
  return (
    <section>
      <div className="row">
        <select value={s.page ?? ''} onChange={(e) => quiet(actions.selectPage(e.target.value))}>
          {s.doc?.pages.map((pg) => (
            <option key={pg.id} value={pg.id}>
              {pg.id} ({pg.objects} objects)
            </option>
          ))}
        </select>
        <button disabled={!s.doc} onClick={() => quiet(actions.newPage())}>New page</button>
        <button disabled={!s.page} onClick={() => quiet(actions.exportPage())}>Export page…</button>
      </div>
      {s.page && (
        <div className="row">
          <button disabled={!s.selected} onClick={() => quiet(actions.addToPage({ type: 'molecule', molecule_id: s.selected }))}>
            + Molecule
          </button>
          <button disabled={!s.reaction} onClick={() => quiet(actions.addToPage({ type: 'reaction', reaction_id: s.reaction }))}>
            + Reaction
          </button>
          <button onClick={() => quiet(actions.addToPage({ type: 'arrow', length_pt: 50, kind: 'forward' }))}>+ Arrow</button>
          <input placeholder="Text" value={text} onChange={(e) => setText(e.target.value)} />
          <button disabled={!text.trim()} onClick={() => quiet(actions.addToPage({ type: 'text', text }).then(() => setText('')))}>
            + Text
          </button>
          <input className="icon-path" title={icon} placeholder="Icon (bioicons-cc0 path)" value={icon} onChange={(e) => setIcon(e.target.value)} />
          <button disabled={!icon} onClick={() => quiet(actions.addToPage({ type: 'icon', icon, width_pt: 40 }))}>+ Icon</button>
        </div>
      )}
      {p && 'code' in p && <p className="err">{p.message}</p>}
      {p && 'svg' in p && (
        <>
          <p>
            {fmt(p.width_pt, 1)} × {fmt(p.height_pt, 1)} pt
            {p.overlaps.length ? ` · overlapping: ${p.overlaps.map((o) => o.join(' / ')).join(', ')}` : ' · no overlaps'}
            {p.outside.length ? ` · outside the page: ${p.outside.join(', ')}` : ''}
          </p>
          <table>
            <thead>
              <tr>
                <th>ID</th>
                <th>X (pt)</th>
                <th>Y (pt)</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {p.objects.map((o) => (
                <tr key={o.id}>
                  <th>{o.id.slice(0, 8)}</th>
                  {(['x_pt', 'y_pt'] as const).map((k) => (
                    <td key={k}>
                      <input
                        type="number"
                        step={1}
                        title={k}
                        key={`${o.id}-${o.transform[k]}`}
                        defaultValue={o.transform[k]}
                        onBlur={(e) => {
                          const v = Number(e.target.value);
                          if (Number.isFinite(v) && v !== o.transform[k]) quiet(actions.moveObject(o.id, { ...o.transform, [k]: v }));
                        }}
                      />
                    </td>
                  ))}
                  <td>
                    <button onClick={() => quiet(actions.removeObject(o.id))}>Remove</button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          <div className="preview">
            <img alt="page preview" src={svgSrc(p.svg)} />
          </div>
        </>
      )}
    </section>
  );
}

function Panels() {
  const s = useSyncExternalStore(subscribe, getState);
  const tab = s.panel;
  const setTab = actions.showPanel;
  const m = s.molecule;
  return (
    <aside className="panels">
      <div className="tabs">
        <button className={tab === 'preview' ? 'sel' : ''} onClick={() => setTab('preview')}>Publication preview</button>
        <button className={tab === 'properties' ? 'sel' : ''} onClick={() => setTab('properties')}>Properties</button>
        <button className={tab === 'pages' ? 'sel' : ''} onClick={() => setTab('pages')}>Pages</button>
      </div>
      {tab === 'preview' && s.preview && (
        <section>
          <p>
            {s.preview.style_id} · {fmt(s.preview.width_pt, 1)} × {fmt(s.preview.height_pt, 1)} pt · bond{' '}
            {s.preview.bond_length_pt} pt ({s.reaction ? 'reaction scheme' : 'committed structure'}, export pipeline)
          </p>
          <div className="preview">
            <img alt="publication preview" src={svgSrc(s.preview.svg)} />
          </div>
          <Conditions />
        </section>
      )}
      {tab === 'pages' && <PagePanel />}
      {tab === 'properties' && m && (
        <section>
          <h4>Standardize and align</h4>
          <div className="row">
            <button disabled={s.busy} onClick={() => quiet(actions.standardize())}>Standardize…</button>
            <button disabled={s.busy} onClick={() => quiet(actions.undoStandardize())}>Undo standardization</button>
            <button disabled={s.busy || (s.doc?.molecules.length ?? 0) < 2} onClick={() => quiet(actions.alignToSelected())}>
              Align all to this
            </button>
          </div>
          <h4>Descriptors</h4>
          <DescribeTable d={s.describe} />
          <h4>Valence check</h4>
          {s.validation?.valid ? (
            <p className="ok">No problems</p>
          ) : (
            <ul className="err">
              {s.validation?.problems.map((p, i) => (
                <li key={i}>
                  {p.type}: {p.message}
                </li>
              ))}
            </ul>
          )}
          <h4>SDF properties ({m.properties.length})</h4>
          <table>
            <tbody>
              {m.properties.map((p, i) => (
                <tr key={i}>
                  <th>{p.name}</th>
                  <td className="pre">{p.value}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <h4>3D conformers</h4>
          <p>
            {m.conformers_3d.length
              ? m.conformers_3d.map((c) => `${c.coords.length} atoms, ${c.valid ? 'valid' : 'stale (structure edited)'}`).join('; ')
              : 'none'}
          </p>
          <h4>Source</h4>
          <p className="pre">
            {String(m.source.file_name ?? '(inline)')} · {String(m.source.format)} record {String(m.source.record)} · line{' '}
            {String(m.source.line)}
            {'\n'}
            {String(m.source.archive ?? '')}
          </p>
        </section>
      )}
    </aside>
  );
}

export function App({ onKetcher }: { onKetcher: (k: Ketcher) => void }) {
  const status = useSyncExternalStore(subscribe, () => getState().status);
  return (
    <div className="app">
      <Toolbar />
      <ConflictBanner />
      <main>
        <MoleculeList />
        <div className="editor">
          <Editor
            staticResourcesUrl=""
            structServiceProvider={structServiceProvider}
            errorHandler={(message) => console.error(message)}
            disableMacromoleculesEditor
            onInit={(k) => {
              attachKetcher(k);
              onKetcher(k);
            }}
          />
        </div>
        <Panels />
      </main>
      <footer>{status}</footer>
    </div>
  );
}
