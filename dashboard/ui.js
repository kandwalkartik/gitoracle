// Inline line icons share a 24px grid. Only constant artwork is inserted verbatim.
const paths = {
  overview:'M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z',
  graph:'M9 5.5a3 3 0 1 1 6 0 3 3 0 0 1-6 0M1.5 18.5a3 3 0 1 1 6 0 3 3 0 0 1-6 0M16.5 18.5a3 3 0 1 1 6 0 3 3 0 0 1-6 0M12 8.5v3.4m-7.5 3.6v-3.6h15v3.6',
  branch:'M6 3v12m2 2Q18 17 18 9M3 18a3 3 0 1 0 6 0 3 3 0 0 0-6 0M15 6a3 3 0 1 0 6 0 3 3 0 0 0-6 0',
  code:'m7 7-5 5 5 5m10-10 5 5-5 5M14.5 4l-5 16',
  changes:'M10 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9l-6-6h-4m4 0v6h6M8 12h5m-2.5-2.5v5M8 18h5',
  shield:'m12 2 8.5 3.5v6c0 5-4.5 8.5-8.5 10.5-4-2-8.5-5.5-8.5-10.5v-6L12 2zm0 5v5m0 3.5v.1',
  flask:'M9 3h6M10 3v6L3.5 19a1.4 1.4 0 0 0 1.2 2h14.6a1.4 1.4 0 0 0 1.2-2L14 9V3M7 14h10',
  pulse:'M2 12h5l3-9 4 18 3-9h5',
  history:'M3 4v6h6M3.5 10a9 9 0 1 1 1.2 7M12 7v5l3 2',
  settings:'m9 4 .7-2h4.6l.7 2 2.2 1.3 2.1-.4 2.3 4-1.5 1.7v2.8l1.5 1.7-2.3 4-2.1-.4L15 20l-.7 2H9.7L9 20l-2.2-1.3-2.1.4-2.3-4 1.5-1.7v-2.8L2.4 9l2.3-4 2.1.4z M8.5 12a3.5 3.5 0 1 0 7 0 3.5 3.5 0 0 0-7 0',
  panel:'M4 3.5h16a2 2 0 0 1 2 2v13a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2v-13a2 2 0 0 1 2-2zM9 4v16',
  right:'m9 6 6 6-6 6', down:'m6 9 6 6 6-6', arrow:'M4 12h16m-6-6 6 6-6 6',
  plus:'M12 5v14M5 12h14', minus:'M5 12h14', close:'m6 6 12 12M18 6 6 18',
  search:'M17 10a7 7 0 1 1-14 0 7 7 0 0 1 14 0m-2 5 6 6',
  book:'M12 6C9 4 5 4 2 5v14c4-1 7-1 10 1 3-2 6-2 10-1V5c-3-1-7-1-10 1Zm0 0v14',
  arrowUp:'M6 18 18 6M6 6h12v12',
  export:'M3 15v4a1.5 1.5 0 0 0 1.5 1.5h15A1.5 1.5 0 0 0 21 19v-4M12 3v12m-5-5 5 5 5-5',
  clock:'M21.5 12a9.5 9.5 0 1 1-19 0 9.5 9.5 0 1 1 19 0M12 6v6l3.5 2',
  expand:'M4 10V4h6m4 0h6v6m0 4v6h-6m-4 0H4v-6',
  play:'m6 4 14 8-14 8z', fit:'M4 10V4h6m4 0h6v6m0 4v6h-6m-4 0H4v-6 M9 9h6v6H9z',
  alert:'M12 3 2 20h20L12 3Zm0 6v5m0 3v.1',
  check:'M4 12l5 5L20 6', box:'M3 7l9-5 9 5v10l-9 5-9-5ZM3 7l9 5 9-5m-9 5v10',
  swap:'M3 7h17l-4-4m5 14H4l4 4', file:'M14 2H5v20h14V7l-5-5Zm0 0v6h5M9 12h6m-6 4h6',
  copy:'M8 8h13v13H8zM4 16H3V3h13v1',
  pr:'M5 8v8m14 0v-5a5 5 0 0 0-5-5h-3m3-3-3 3 3 3 M2.5 5.5a2.5 2.5 0 1 0 5 0 2.5 2.5 0 0 0-5 0 M2.5 18.5a2.5 2.5 0 1 0 5 0 2.5 2.5 0 0 0-5 0 M16.5 18.5a2.5 2.5 0 1 0 5 0 2.5 2.5 0 0 0-5 0',
  jump:'M14 3h7v7m0-7L10 14M9 5H3v16h16v-6',
  pie:'M10 3a9 9 0 1 0 11 11H10ZM14 2v8h8a9 9 0 0 0-8-8Z',
  folder:'M2 6a2 2 0 0 1 2-2h5l3 3h8a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2Z',
  layers:'M2 7l10-5 10 5-10 5zM2 12l10 5 10-5m-20 5 10 5 10-5',
  refresh:'M20 10a8 8 0 0 0-14-4l-3 4m0-6v6h6m-5 4a8 8 0 0 0 14 4l3-4m0 6v-6h-6'
}
export const icon = (name,size=18) => '<svg width="'+size+'" height="'+size+'" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="'+paths[name]+'"/></svg>'
export const $ = s => document.querySelector(s)
export const all = s => [...document.querySelectorAll(s)]
export const esc = value => String(value ?? '').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))
export const num = n => Number(n).toLocaleString('en-US')
export const tag = (text, tone='neutral') => '<span class="tag '+tone+'">'+esc(text)+'</span>'
export const short = id => id.split(':').pop().split('.').pop()
export const tones = {ADDED:'mint', REMOVED:'red', MODIFIED:'blue'}
export const titleCase = s => s[0].toUpperCase()+s.slice(1).toLowerCase()
export const ruleNames = {PY_SIGNATURE_INCOMPATIBLE:'Incompatible signature',PY_REMOVED_CALLED_SYMBOL:'Removed callable',
 PY_REMOVED_IMPORTED_CLASS:'Removed class import',PY_REMOVED_IMPORTED_FUNCTION:'Removed function import',
 PY_UNRESOLVED:'Unresolved reference',PY_TRAVERSAL_LIMIT:'Traversal limit',PY_REVERSE_DEPENDENCY:'Dependency path'}
export const sourceLabel = loc => loc.path+':'+loc.line
export const pages = {
 overview:['Overview','overview'],graph:['Dependency graph','graph'],changes:['Changed symbols','code'],
 issues:['Compatibility','shield'],tests:['Test impact','flask'],diagnostics:['Diagnostics','pulse'],
 history:['Run history','history']
}
