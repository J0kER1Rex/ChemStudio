// Application state and actions. The UI renders `getState()`; the self-test
// drives the same `actions`, so both exercise one code path.
import { invoke } from '@tauri-apps/api/core';
import { listen } from '@tauri-apps/api/event';
import { getCurrentWindow } from '@tauri-apps/api/window';
import type { Ketcher } from 'ketcher-core';

export type MolSummary = {
  id: string;
  name: string;
  graph_revision: number;
  atoms: number;
  properties: number;
  conformers: number;
  format: string;
};
export type ReactionSummary = {
  id: string;
  name: string;
  reactants: number;
  agents: number;
  products: number;
  conditions: { above: string[]; below: string[] };
};
export type PageSummary = { id: string; width_pt: number | null; height_pt: number | null; objects: number };
export type DocSummary = {
  document_id: string;
  revision: number;
  style_id: string;
  path: string;
  sources: string[];
  molecules: MolSummary[];
  reactions: ReactionSummary[];
  pages: PageSummary[];
};
export type PagePreview = {
  page_id: string;
  width_pt: number;
  height_pt: number;
  objects: { id: string; bbox: [number, number, number, number]; transform: Transform }[];
  overlaps: [string, string][];
  outside: string[];
  svg: string;
};
export type Transform = { x_pt: number; y_pt: number; rotation_deg: number; scale: number };
export type StandardizeResult = { molecule_id: string; changed: boolean; before: string; after: string };
export type CoreError = { code: string; message: string; details?: Record<string, unknown> };
export type Problem = { atoms: number[]; type: string; message: string };
export type Validation = { valid: boolean; problems: Problem[]; smiles?: string };
export type Describe = {
  formula: string;
  mw: number;
  exact_mass: number;
  logp: number;
  tpsa: number;
  hbd: number;
  hba: number;
  heavy_atoms: number;
};
export type Preview = { svg: string; style_id: string; width_pt: number; height_pt: number; bond_length_pt: number };
export type Molecule = {
  id: string;
  name: string;
  graph_revision: number;
  ket: unknown;
  conformers_3d: { valid: boolean; coords: number[][] }[];
  properties: { name: string; value: string }[];
  source: Record<string, unknown>;
};
type Edit = { molecule_id: string; before: unknown; after: unknown };

export type State = {
  doc: DocSummary | null;
  selected: string | null;
  molecule: Molecule | null;
  /** A reaction shown in the preview (and exported) instead of the selected molecule. */
  reaction: string | null;
  page: string | null;
  pagePreview: PagePreview | CoreError | null;
  panel: 'preview' | 'properties' | 'pages';
  dirty: boolean;
  conflict: { disk_revision: number } | null;
  styles: { id: string; name: string; bond_length_pt: number }[];
  preview: Preview | null;
  describe: Describe | CoreError | null;
  validation: Validation | null;
  undo: Edit[];
  redo: Edit[];
  status: string;
  busy: boolean;
};

let state: State = {
  doc: null,
  selected: null,
  molecule: null,
  reaction: null,
  page: null,
  pagePreview: null,
  panel: 'preview',
  dirty: false,
  conflict: null,
  styles: [],
  preview: null,
  describe: null,
  validation: null,
  undo: [],
  redo: [],
  status: 'Ready',
  busy: false,
};
const listeners = new Set<() => void>();
export const getState = () => state;
export const subscribe = (f: () => void) => {
  listeners.add(f);
  return () => void listeners.delete(f);
};
function set(patch: Partial<State>) {
  state = { ...state, ...patch };
  listeners.forEach((f) => f());
}

const call = <T>(name: string, args: Record<string, unknown> = {}) => invoke<T>('core_call', { name, args });

/** Molecule format of a picked file; null for .rxn / .rsmi, which the core imports as reactions. */
export const formatOf = (path: string) => {
  const ext = path.toLowerCase().split('.').pop() ?? '';
  if (['sdf', 'sd'].includes(ext)) return 'sdf';
  if (['mol', 'ket', 'cdxml', 'cdx', 'inchi'].includes(ext)) return ext;
  if (['rxn', 'rsmi'].includes(ext)) return null;
  return 'smiles';
};

// ---- editor link: draft = Ketcher canvas differs from the committed KET ----
let ketcher: Ketcher | null = null;
let baseline = '';
let loading = false;

export function attachKetcher(k: Ketcher) {
  ketcher = k;
  k.editor.subscribe('change', () => void refreshDirty());
}

async function refreshDirty() {
  if (!ketcher || loading || !state.selected) return;
  const base = baseline;
  const now = await ketcher.getKet();
  if (!loading && base === baseline) set({ dirty: now !== baseline });
}

export const draftKet = async () => (ketcher ? JSON.parse(await ketcher.getKet()) : null);

async function run<T>(label: string, fn: () => Promise<T>): Promise<T> {
  set({ busy: true, status: `${label}…` });
  try {
    const out = await fn();
    set({ busy: false, status: `${label}: done` });
    return out;
  } catch (e) {
    const err = e as CoreError;
    if (err?.code === 'REVISION_CONFLICT') {
      set({ conflict: { disk_revision: Number(err.details?.current_revision ?? NaN) } });
    }
    set({ busy: false, status: `${label} failed: ${err?.code ?? ''} ${err?.message ?? String(e)}` });
    throw e;
  }
}

/** Document summary after a write; pages show document molecules, so their preview follows. */
async function refreshDoc(doc?: DocSummary) {
  set({ doc: doc ?? (await call<DocSummary>('document_inspect')) });
  if (state.doc?.pages.length) await refreshPage();
}

/** Panels for the committed molecule: preview, descriptors, validation. */
export async function refreshPanels() {
  const id = state.selected;
  const shown = state.reaction ? { reaction_id: state.reaction } : { molecule_id: id };
  if (!id && !state.reaction) return set({ preview: null, describe: null, validation: null });
  if (!id) return set({ preview: await call<Preview>('render_preview', shown).catch(() => null), describe: null, validation: null });
  const [preview, describe, validation] = await Promise.all([
    call<Preview>('render_preview', shown).catch(() => null),
    call<Describe>('molecule_describe', { molecule_id: id }).catch((e: CoreError) => e),
    call<Validation>('molecule_validate', { molecule_id: id }).catch(() => null),
  ]);
  set({ preview, describe, validation });
}

async function loadMolecule(id: string | null) {
  if (!id || !state.doc?.molecules.some((m) => m.id === id)) {
    set({ selected: null, molecule: null, dirty: false });
    await ketcher?.setMolecule('');
    return refreshPanels();
  }
  set({ preview: null, describe: null, validation: null }); // never show the previous molecule's panels
  const r = await call<{ molecule: Molecule }>('molecule_inspect', { molecule_id: id });
  loading = true;
  try {
    await ketcher?.setMolecule(JSON.stringify(r.molecule.ket));
    baseline = (await ketcher?.getKet()) ?? '';
  } finally {
    loading = false;
  }
  set({ selected: id, molecule: r.molecule, dirty: false, reaction: null });
  await refreshPanels();
}

/** Page layout and SVG from the export pipeline (canvas_preview); errors are shown in place. */
async function refreshPage() {
  const page = state.doc?.pages.some((p) => p.id === state.page) ? state.page : (state.doc?.pages[0]?.id ?? null);
  set({ page, pagePreview: page ? await call<PagePreview>('canvas_preview', { page_id: page }).catch((e: CoreError) => e) : null });
}

async function loaded(doc: DocSummary, select?: string | null) {
  set({ doc, conflict: null, undo: [], redo: [] });
  await loadMolecule(select ?? doc.molecules[0]?.id ?? null);
  await refreshPage(); // `doc` came from the open/reload command, not refreshDoc
}

const nextY = () => {
  const p = state.pagePreview;
  return p && 'objects' in p && p.objects.length ? Math.max(...p.objects.map((o) => o.bbox[3])) + 12 : 10;
};

async function onExternalChange() {
  if (state.dirty) {
    const disk = await invoke<DocSummary>('core_call', { name: 'document_inspect', args: {} }).catch(() => null);
    set({
      conflict: { disk_revision: disk?.revision ?? NaN },
      status: 'The file was changed by another program. Your unsaved edit is kept.',
    });
  } else {
    await actions.reload();
  }
}

/** True when nothing unsaved would be lost, or the user agrees to drop the draft. */
export const confirmDiscard = (what: string) =>
  !state.dirty || window.confirm(`${what} will discard the unsaved structure edit. Continue?`);

const pickProject = (save: boolean) =>
  invoke<string | null>(save ? 'dialog_save' : 'dialog_open', save ? {} : { kind: 'project' });

export const actions = {
  async init() {
    await listen('document-changed', () => void onExternalChange());
    await getCurrentWindow().onCloseRequested((e) => {
      if (!confirmDiscard('Closing the window')) e.preventDefault();
    });
    try {
      set({ styles: (await invoke<{ styles: State['styles'] }>('core_call', { name: 'style_list', args: {} })).styles });
    } catch {
      /* style_list needs an open document; loaded again after New/Open */
    }
  },

  async newProject(path?: string) {
    if (!confirmDiscard('A new project')) return;
    path ??= (await pickProject(true)) ?? undefined;
    if (!path) return;
    await run('New project', async () => {
      await loaded(await invoke<DocSummary>('project_new', { path }));
      await actions.loadStyles();
    });
  },

  async openProject(path?: string) {
    if (!confirmDiscard('Opening a project')) return;
    path ??= (await pickProject(false)) ?? undefined;
    if (!path) return;
    await run('Open', async () => {
      await loaded(await invoke<DocSummary>('project_open', { path }));
      await actions.loadStyles();
    });
  },

  async loadStyles() {
    set({ styles: (await call<{ styles: State['styles'] }>('style_list')).styles });
  },

  async importFile(path?: string) {
    if (!confirmDiscard('Importing')) return null;
    path ??= (await invoke<string | null>('dialog_open', { kind: 'import' })) ?? undefined;
    if (!path) return null;
    return run('Import', async () => {
      const out = await invoke<{ molecule_ids?: string[]; reaction_ids?: string[]; errors: unknown[] }>('import_file', {
        path,
        format: formatOf(path),
      });
      await refreshDoc();
      if (out.reaction_ids?.length) {
        set({ reaction: out.reaction_ids[0] });
        await refreshPanels();
      } else {
        await loadMolecule(out.molecule_ids?.[0] ?? null);
      }
      return out;
    });
  },

  async importText(data: string, format = 'smiles') {
    if (!confirmDiscard('Importing')) return null;
    return run('Import', async () => {
      const out = await call<{ molecule_ids: string[]; errors: unknown[] }>('molecule_import', { format, data });
      await refreshDoc();
      await loadMolecule(out.molecule_ids[0]);
      return out;
    });
  },

  async select(id: string) {
    if (!confirmDiscard('Switching molecules')) return;
    await run('Load', () => loadMolecule(id));
  },

  /** Show a reaction scheme in the preview; Export then writes the scheme. */
  async selectReaction(id: string) {
    set({ reaction: id });
    await run('Reaction', refreshPanels);
  },

  async setConditions(reaction_id: string, above: string[], below: string[]) {
    await run('Conditions', async () => {
      await call('reaction_update', { reaction_id, conditions: { above, below } });
      await refreshDoc();
      await refreshPanels();
    });
  },

  /** Explicit standardization of the selected molecule: preview first, apply only on confirmation. */
  async standardize(operations = ['largest_fragment', 'neutralize', 'canonical_tautomer'], ask = window.confirm) {
    const id = state.selected;
    if (!id || !confirmDiscard('Standardizing')) return null;
    return run('Standardize', async () => {
      const args = { molecule_ids: [id], operations };
      const preview = await call<{ results: StandardizeResult[] }>('molecule_standardize', { ...args, dry_run: true });
      const r = preview.results[0];
      if (!r.changed) return preview;
      if (!ask(`Standardize (${operations.join(', ')}):\n${r.before}\n→ ${r.after}\n\nUndo is available afterwards.`)) return null;
      const out = await call<{ results: StandardizeResult[] }>('molecule_standardize', args);
      await refreshDoc();
      await loadMolecule(id);
      return out;
    });
  },

  async undoStandardize() {
    const id = state.selected;
    if (!id || !confirmDiscard('Undoing the standardization')) return;
    await run('Undo standardization', async () => {
      await call('molecule_standardize', { molecule_ids: [id], undo: true });
      await refreshDoc();
      await loadMolecule(id);
    });
  },

  /** Lay out every other molecule with its common core where the selected one has it (2D only). */
  async alignToSelected() {
    const id = state.selected;
    if (!id || !state.doc || !confirmDiscard('Aligning')) return null;
    const others = state.doc.molecules.map((m) => m.id).filter((m) => m !== id);
    return run('Align', async () => {
      const out = await call<{ results: { matched: boolean }[] }>('molecule_align', {
        molecule_ids: [id, ...others],
        reference_id: id,
      });
      await refreshDoc();
      await loadMolecule(id);
      set({ status: `Align: ${out.results.filter((r) => r.matched).length} of ${others.length} share the core` });
      return out;
    });
  },

  showPanel(panel: State['panel']) {
    set({ panel });
  },

  // ---- figure pages (canvas_*) ----
  async newPage() {
    await run('New page', async () => {
      set({ page: (await call<{ page_id: string }>('canvas_create', {})).page_id });
      await refreshDoc();
    });
  },

  async selectPage(id: string) {
    set({ page: id });
    await run('Page', refreshPage);
  },

  /** Add an object below the page's current content (`object` without its transform). */
  async addToPage(object: Record<string, unknown>) {
    const page_id = state.page;
    if (!page_id) return;
    await run('Add to page', async () => {
      await call('canvas_patch', { page_id, ops: [{ op: 'add', object: { ...object, transform: { x_pt: 10, y_pt: nextY() } } }] });
      await refreshDoc();
    });
  },

  async moveObject(object_id: string, transform: Transform) {
    const page_id = state.page;
    if (!page_id) return;
    await run('Move', async () => {
      await call('canvas_patch', { page_id, ops: [{ op: 'update', object_id, transform }] });
      await refreshPage();
    });
  },

  async removeObject(object_id: string) {
    const page_id = state.page;
    if (!page_id) return;
    await run('Remove', async () => {
      await call('canvas_patch', { page_id, ops: [{ op: 'remove', object_id }] });
      await refreshDoc();
    });
  },

  async exportPage(path?: string) {
    const page = state.page;
    if (!page) return null;
    path ??= (await invoke<string | null>('dialog_save', { kind: 'image' })) ?? undefined;
    if (!path) return null;
    return run('Export page', () => invoke<{ output: string; bytes: number }>('export_file', { pageId: page, path }));
  },

  /** Store the editor draft as a new revision of the selected molecule. */
  async commit() {
    const id = state.selected;
    if (!id || !ketcher) return;
    const after = await draftKet();
    const before = state.molecule?.ket;
    await run('Commit', async () => {
      await call('molecule_patch', { molecule_id: id, ops: [{ op: 'replace_ket', ket: after }] });
      set({ undo: [...state.undo, { molecule_id: id, before, after }], redo: [] });
      await refreshDoc();
      await loadMolecule(id);
    });
  },

  async undo() {
    const edit = state.undo.at(-1);
    if (!edit) return;
    await run('Undo', async () => {
      await call('molecule_patch', { molecule_id: edit.molecule_id, ops: [{ op: 'replace_ket', ket: edit.before }] });
      set({ undo: state.undo.slice(0, -1), redo: [...state.redo, edit] });
      await refreshDoc();
      await loadMolecule(edit.molecule_id);
    });
  },

  async redo() {
    const edit = state.redo.at(-1);
    if (!edit) return;
    await run('Redo', async () => {
      await call('molecule_patch', { molecule_id: edit.molecule_id, ops: [{ op: 'replace_ket', ket: edit.after }] });
      set({ redo: state.redo.slice(0, -1), undo: [...state.undo, edit] });
      await refreshDoc();
      await loadMolecule(edit.molecule_id);
    });
  },

  async setStyle(style_id: string) {
    await run('Style', async () => {
      await call('style_apply', { style_id });
      await refreshDoc();
      await refreshPanels();
    });
  },

  /** Export the committed structure (SVG / vector PDF / 600 ppi PNG) through the publication pipeline. */
  async exportImage(path?: string) {
    const target = state.reaction ? { reactionId: state.reaction } : { moleculeId: state.selected };
    if (!state.reaction && !state.selected) return null;
    path ??= (await invoke<string | null>('dialog_save', { kind: 'image' })) ?? undefined;
    if (!path) return null;
    return run('Export', () => invoke<{ output: string; bytes: number }>('export_file', { ...target, path }));
  },

  async validateDraft() {
    const ket = await draftKet();
    if (ket) set({ validation: await call<Validation>('molecule_validate', { ket }) });
  },

  /** Discard the draft and take the file as it is on disk. */
  async reload() {
    await run('Reload', async () => loaded(await invoke<DocSummary>('project_reload'), state.selected));
  },

  /** Keep editing; a later commit still meets REVISION_CONFLICT, never overwrites. */
  keepDraft() {
    set({ conflict: null, status: 'Unsaved edit kept; the file on disk is newer.' });
  },

  /** Save a copy (with the unsaved draft, if any) and continue in the copy. */
  async saveAs(path?: string, force = false) {
    if (!path) {
      path = (await pickProject(true)) ?? undefined;
      force = true; // the save dialog already asked before overwriting
    }
    if (!path) return;
    const draft = state.dirty && state.selected ? { molecule_id: state.selected, ket: await draftKet() } : null;
    const keep = state.selected;
    await run('Save as', async () => loaded(await invoke<DocSummary>('project_save_as', { path, draft, force }), keep));
  },
};
