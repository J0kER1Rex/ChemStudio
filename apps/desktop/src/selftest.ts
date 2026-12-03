// Scripted end-to-end self-test (VITE_SELFTEST=1 build with the `selftest` cargo feature).
// S0: offline Ketcher load and KET round trips. S1 (when the input names a workdir):
// new -> import multi-record SDF -> edit in Ketcher -> commit -> undo/redo -> style ->
// preview == export -> worker kill -> external commits with and without a draft ->
// save as -> reopen. At checkpoints the external harness acts (kills the worker,
// commits through `chemstudio.exe mcp serve`) and acknowledges.
import { invoke } from '@tauri-apps/api/core';
import type { Ketcher } from 'ketcher-core';
import { getCurrentWindow } from '@tauri-apps/api/window';
import { actions, getState, refreshPanels, subscribe, type CoreError, type Describe, type Molecule } from './store';
import { collected } from './probe';

type Input = { ket?: string; workdir?: string; sdf_path?: string; rxn_path?: string; edit_index?: number; editor_bench?: boolean };
type Ket = { root: { nodes: { $ref: string }[] } } & Record<string, { atoms: { label: string }[]; bonds?: { atoms: number[] }[] }>;

let resolveKetcher: (k: Ketcher) => void = () => {};
const ready = new Promise<Ketcher>((resolve) => (resolveKetcher = resolve));
export const ketcherReady = (k: Ketcher) => resolveKetcher(k);

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));
const st = getState;
const checkpoint = (name: string, data: Record<string, unknown> = {}) => invoke('selftest_checkpoint', { name, data });

async function waitFor(what: string, cond: () => boolean, ms = 20_000) {
  const t0 = Date.now();
  while (!cond()) {
    if (Date.now() - t0 > ms) throw new Error(`timeout waiting for ${what}`);
    await sleep(50);
  }
}

const formula = () => (st().describe as Describe | null)?.formula ?? (st().describe as CoreError | null)?.code;

/** Edit the canvas through Ketcher: relabel one atom chosen by `pick`. */
async function editAtom(k: Ketcher, pick: (ket: Ket, node: string) => number, label: string) {
  const ket = JSON.parse(await k.getKet()) as Ket;
  const node = ket.root.nodes[0].$ref;
  ket[node].atoms[pick(ket, node)].label = label;
  await k.setMolecule(JSON.stringify(ket));
  await waitFor('draft flag', () => st().dirty);
}

const terminalCarbon = (ket: Ket, node: string) => {
  const degree = new Map<number, number>();
  for (const b of ket[node].bonds ?? []) for (const a of b.atoms) degree.set(a, (degree.get(a) ?? 0) + 1);
  return ket[node].atoms.findIndex((a, i) => a.label === 'C' && degree.get(i) === 1);
};

const molSnapshot = (m: Molecule | null) =>
  m && { id: m.id, name: m.name, graph_revision: m.graph_revision, conformers_valid: m.conformers_3d.map((c) => c.valid) };

async function openAndInspect(path: string, id: string) {
  await actions.openProject(path);
  await actions.select(id);
  return {
    path: st().doc?.path,
    revision: st().doc?.revision,
    style_id: st().doc?.style_id,
    molecules: st().doc?.molecules.length,
    sources: st().doc?.sources,
    formula: formula(),
    molecule: molSnapshot(st().molecule),
  };
}

async function s1(k: Ketcher, input: Required<Pick<Input, 'workdir' | 'sdf_path'>> & Input) {
  const out: Record<string, unknown> = {};
  const loopPath = `${input.workdir}\\loop.chemproj`;
  await actions.newProject(loopPath);
  out.created = { revision: st().doc?.revision, styles: st().styles.map((s) => s.id) };

  const imp = (await actions.importFile(input.sdf_path))!;
  const ids = imp.molecule_ids!;
  out.import = {
    ids,
    errors: imp.errors,
    revision: st().doc?.revision,
    sources: st().doc?.sources,
    molecules: st().doc?.molecules.map(({ name, atoms, conformers, properties }) => ({ name, atoms, conformers, properties })),
  };

  const target = ids[input.edit_index ?? 1];
  // Switching molecules must never show the previous molecule's panels.
  const firstFormula = formula();
  const seen: (string | undefined)[] = [];
  const unsubscribe = subscribe(() => seen.push(st().selected === target ? formula() : undefined));
  await actions.select(target);
  unsubscribe();
  out.panel_switch = { previous: firstFormula, stale: seen.filter((f) => f === firstFormula).length, states: seen.length };
  out.before_edit = {
    formula: formula(),
    validation: st().validation,
    properties: st().molecule?.properties,
    molecule: molSnapshot(st().molecule),
    preview: { style: st().preview?.style_id, bond: st().preview?.bond_length_pt },
  };

  await editAtom(k, (ket, node) => ket[node].atoms.findIndex((a) => a.label === 'O'), 'N');
  out.draft = { dirty: st().dirty, revision: st().doc?.revision };
  await actions.commit();
  out.after_commit = { revision: st().doc?.revision, dirty: st().dirty, formula: formula(), molecule: molSnapshot(st().molecule) };
  await actions.undo();
  out.after_undo = { revision: st().doc?.revision, formula: formula() };
  await actions.redo();
  out.after_redo = { revision: st().doc?.revision, formula: formula() };

  await actions.setStyle('nature');
  out.style = { doc: st().doc?.style_id, preview: st().preview?.style_id, bond: st().preview?.bond_length_pt, revision: st().doc?.revision };
  const exported = await invoke<{ output: string }>('core_call', {
    name: 'render_export',
    args: { molecule_id: target, format: 'svg', output: 'preview_check.svg', force: true },
  });
  out.preview_vs_export = { output: exported.output, preview_svg: st().preview?.svg };
  const files: Record<string, string> = {};
  for (const ext of ['svg', 'pdf', 'png']) {
    files[ext] = (await actions.exportImage(`${input.workdir}\\gui_export.${ext}`))!.output;
  }
  out.gui_export = { files, compared: await checkpoint('exported', { document_id: 'loop', molecule_id: target, files }) };

  const pid = await invoke<number | null>('selftest_worker_pid');
  await checkpoint('kill-worker', { pid });
  await refreshPanels();
  out.worker_kill = { old_pid: pid, new_pid: await invoke<number | null>('selftest_worker_pid'), formula: formula() };

  const rev1 = st().doc!.revision;
  await checkpoint('external-clean', { document_id: 'loop', revision: rev1, molecule_id: ids[0] });
  await waitFor('automatic reload', () => (st().doc?.revision ?? 0) > rev1 && !st().busy);
  out.external_clean = { before: rev1, after: st().doc?.revision, conflict: st().conflict, dirty: st().dirty };

  await editAtom(k, terminalCarbon, 'Cl');
  const draft = await k.getKet();
  const rev2 = st().doc!.revision;
  await checkpoint('external-dirty', { document_id: 'loop', revision: rev2, molecule_id: ids[0] });
  await waitFor('conflict banner', () => st().conflict !== null);
  await checkpoint('conflict-visible'); // the harness may screenshot the banner here

  // Unsaved draft: New / Open / Import / closing the window all ask first; answer No.
  const asked: string[] = [];
  const confirm0 = window.confirm;
  window.confirm = (message?: string) => (asked.push(String(message)), false);
  const before = { path: st().doc?.path, molecules: st().doc?.molecules.length };
  await actions.newProject(`${input.workdir}\\never_created.chemproj`);
  await actions.openProject(`${input.workdir}\\loop_draft.chemproj`);
  await actions.importText('CCO');
  await getCurrentWindow().close();
  await sleep(500);
  window.confirm = confirm0;
  out.guards = {
    asked,
    unchanged: st().doc?.path === before.path && st().doc?.molecules.length === before.molecules,
    dirty: st().dirty,
    canvas_kept: (await k.getKet()) === draft,
  };
  let commitError: string | null = null;
  try {
    await actions.commit();
  } catch (e) {
    commitError = (e as CoreError).code;
  }
  out.external_dirty = {
    window_revision: st().doc?.revision,
    conflict: st().conflict,
    dirty: st().dirty,
    canvas_kept: (await k.getKet()) === draft,
    commit_error: commitError,
  };

  const copyPath = `${input.workdir}\\loop_draft.chemproj`;
  await actions.saveAs(copyPath);
  out.save_as = { path: st().doc?.path, revision: st().doc?.revision, dirty: st().dirty, formula: formula() };

  out.reopen_original = await openAndInspect(loopPath, target);
  out.reopen_copy = await openAndInspect(copyPath, target);
  if (input.rxn_path) out.s3 = await s3(input.workdir, input.rxn_path, target);
  return out;
}

/** S3 in the GUI (on loop_draft): reaction file import and export, explicit standardization with
 * preview / undo, alignment, and a figure page exported here and by the CLI (compared by the harness). */
async function s3(workdir: string, rxnPath: string, target: string) {
  const out: Record<string, unknown> = {};
  const rev0 = st().doc!.revision;
  const imp = (await actions.importFile(rxnPath))!;
  const reaction = imp.reaction_ids![0];
  out.reaction = { ids: imp.reaction_ids, shown: st().reaction, preview_style: st().preview?.style_id, revision: st().doc?.revision };
  await actions.setConditions(reaction, ['Pd(PPh3)4, K2CO3'], ['toluene/H2O, 90 °C']);
  out.reaction_svg_has_subscript = st().preview?.svg.includes('PPh<tspan') ?? false;

  // Imported as given; standardization is previewed, declined (nothing written), applied, then undone.
  const salt = (await actions.importText('C[C@H](N)C(=O)[O-].[Na+] alanine_na'))!.molecule_ids![0];
  const smiles = async () => (await invoke<{ smiles: string }>('core_call', { name: 'molecule_validate', args: { molecule_id: salt } })).smiles;
  const asked: string[] = [];
  const ops = ['largest_fragment', 'neutralize'];
  const revImport = st().doc!.revision;
  const declined = await actions.standardize(ops, (m) => (asked.push(String(m)), false));
  const afterDecline = { revision: st().doc!.revision, smiles: await smiles() };
  await actions.standardize(ops, (m) => (asked.push(String(m)), true));
  const applied = { revision: st().doc!.revision, smiles: await smiles(), graph_revision: st().molecule?.graph_revision };
  await actions.undoStandardize();
  out.standardize = {
    imported: { revision: revImport },
    declined: { result: declined, ...afterDecline },
    asked,
    applied,
    undone: { revision: st().doc!.revision, smiles: await smiles(), graph_revision: st().molecule?.graph_revision },
  };
  // benzene, ethyl acetate, caffeine and alanine share no core: refused, nothing written.
  await actions.select(st().doc!.molecules[0].id);
  const revAlign = st().doc!.revision;
  const alignError = await actions.alignToSelected().then(() => null, (e: CoreError) => e.code);
  out.align = { error: alignError, before: revAlign, after: st().doc?.revision };

  await actions.newPage();
  const page = st().page!;
  await actions.addToPage({ type: 'text', text: 'Figure 1. Suzuki coupling', bold: true, size_pt: 9 });
  await actions.addToPage({ type: 'reaction', reaction_id: reaction });
  await actions.addToPage({ type: 'molecule', molecule_id: target });
  const pv = st().pagePreview;
  out.page = { id: page, objects: pv && 'objects' in pv ? pv.objects.length : null, overlaps: pv && 'overlaps' in pv ? pv.overlaps : null };
  actions.showPanel('pages');
  await sleep(300);
  await checkpoint('pages-visible');

  const files: Record<string, string> = {};
  for (const ext of ['svg', 'pdf', 'png']) files[ext] = (await actions.exportPage(`${workdir}\\gui_page.${ext}`))!.output;
  await actions.selectReaction(reaction);
  files.reaction_pdf = (await actions.exportImage(`${workdir}\\gui_reaction.pdf`))!.output;
  out.exports = { files, compared: await checkpoint('page-exported', { document_id: 'loop_draft', page_id: page, reaction_id: reaction, files }) };
  out.revisions = { before: rev0, after: st().doc?.revision };
  return out;
}

export async function start() {
  const input = await invoke<Input | null>('selftest_input');
  if (!input) return;
  const report: Record<string, unknown> = {};
  const t0 = performance.now();
  try {
    const k = await Promise.race([
      ready,
      new Promise<never>((_, reject) => setTimeout(() => reject(new Error('Ketcher init deadline')), 60_000)),
    ]);
    report.init_ms = Math.round(performance.now() - t0);
    const aspirin = 'CC(=O)Oc1ccccc1C(=O)O';
    await k.setMolecule(aspirin);
    const ket1 = await k.getKet();
    await k.setMolecule(ket1);
    const ket2 = await k.getKet();
    report.from_smiles = { input: aspirin, ket1, ket2, smiles: await k.getSmiles() };
    // Editor speed: load + read back a 97-heavy-atom peptide, 5 times.
    const big = 'CC(C)C[C@@H](C(=O)N[C@@H](Cc1ccc(O)cc1)C(=O)N[C@@H](CC(N)=O)C(=O)N[C@@H](Cc1c[nH]c2ccccc12)C(=O)N[C@@H](CCCNC(N)=N)C(=O)N[C@@H](Cc1ccccc1)C(=O)N[C@@H](CO)C(=O)N[C@@H](C(C)C)C(=O)NCC(=O)O)NC(=O)[C@H](Cc1ccc(O)cc1)NC(=O)C';
    const editMs: number[] = [];
    for (let i = 0; i < (input.editor_bench ? 5 : 0); i++) {
      const t = performance.now();
      await k.setMolecule(big);
      await k.getKet();
      editMs.push(Math.round(performance.now() - t));
    }
    report.editor_large_ms = editMs;
    if (input.ket) {
      await k.setMolecule(input.ket);
      report.from_engine_ket = { ket: await k.getKet(), smiles: await k.getSmiles() };
    }
    if (input.workdir && input.sdf_path) report.s1 = await s1(k, { ...input, workdir: input.workdir, sdf_path: input.sdf_path });
  } catch (e) {
    report.error = `${String(e)}\n${(e as Error)?.stack ?? JSON.stringify(e)}`;
    report.status = st().status;
  }
  report.resources = performance.getEntriesByType('resource').map((r) => ({
    name: r.name,
    status: (r as PerformanceResourceTiming & { responseStatus?: number }).responseStatus ?? null,
  }));
  report.page = location.href;
  report.failures = collected.failures;
  report.console_errors = collected.consoleErrors;
  report.csp_violations = collected.violations;
  await invoke('selftest_finish', { report: JSON.stringify(report) });
}
