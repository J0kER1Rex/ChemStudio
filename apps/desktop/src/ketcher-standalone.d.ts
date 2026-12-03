// ketcher-standalone's package.json "exports" gives this subpath no types; it has the same API as the main entry.
declare module 'ketcher-standalone/dist/binaryWasmNoRender' {
  export * from 'ketcher-standalone';
}
