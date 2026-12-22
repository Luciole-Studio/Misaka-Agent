import { createLucideIcon } from 'lucide-react'

// Outline and translucent fill use the same foreground so active, hover and alternate palettes agree.
const tint = { fill: 'currentColor', fillOpacity: '.12' }
export const ProjectFolder = createLucideIcon('ProjectFolder', [
  ['path', { d: 'M2.75 7.25V6a2 2 0 0 1 2-2H9l2.5 2.5h7.75a2 2 0 0 1 2 2v.75', key: 'tab' }],
  ['path', { d: 'M2.75 9.25h18.5v8.5a2 2 0 0 1-2 2H4.75a2 2 0 0 1-2-2z', ...tint, key: 'face' }],
])
export const OpenBook = createLucideIcon('OpenBook', [
  [
    'path',
    {
      d: 'M12 6.5c-2.6-2-5.5-2.3-9.5-1.5v14c4-1 7.2-.6 9.5 1 2.3-1.6 5.5-2 9.5-1V5c-4-.8-6.9-.5-9.5 1.5ZM12 6.5V20',
      ...tint,
      key: 'cover',
    },
  ],
  ['path', { d: 'M6 9h2.5M6 12h2.5', key: 'lines' }],
])
export const Paper = createLucideIcon('Paper', [
  ['rect', { x: '4.75', y: '3', width: '14.5', height: '18', rx: '2.4', ...tint, key: 'sheet' }],
  ['path', { d: 'M8.5 8h7m-7 4h7m-7 4h4', key: 'text' }],
])
export const Orbit = createLucideIcon('Orbit', [
  ['circle', { cx: '12', cy: '12', r: '7.8', ...tint, key: 'planet' }],
  [
    'path',
    {
      d: 'M4.2 11.1C1.9 13 1 14.6 1.6 15.7c1.1 2.1 6.8 1.3 12.1-1 5.6-2.3 9.6-5.6 8.7-7.4-.5-1.1-2.3-1.3-4.7-1.1',
      key: 'ring',
    },
  ],
])
export const ModelLayers = createLucideIcon('ModelLayers', [
  ['path', { d: 'm12 3 9.5 5-9.5 5-9.5-5L12 3Z', ...tint, key: 'top' }],
  ['path', { d: 'm2.5 12 9.5 5 9.5-5m-19 4 9.5 5 9.5-5', key: 'layers' }],
])
export const examplesIcons = [OpenBook, Paper, Orbit]
