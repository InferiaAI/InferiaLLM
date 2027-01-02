// Compile the repository guides with the dashboard's existing Markdown renderer.
import { execFileSync } from 'node:child_process'
import { existsSync, mkdirSync, readFileSync, readdirSync, writeFileSync } from 'node:fs'
import { dirname, join, resolve } from 'node:path'
import { createElement as h } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import Markdown from 'react-markdown'
import gfm from 'remark-gfm'

const root = resolve(import.meta.dirname, '../../..')
const read = file => readFileSync(join(root, file), 'utf8')
const svg = file => 'data:image/svg+xml;base64,' + Buffer.from(read(file)).toString('base64')
const sha = process.env.GITHUB_SHA || execFileSync('git', ['rev-parse', 'HEAD'], { cwd: root, encoding: 'utf8' }).trim()
if (!/^[0-9a-f]{40}$/.test(sha)) throw Error('Expected a full commit ID')
const repo = 'https://github.com/InferiaAI/InferiaLLM/blob/' + sha + '/'
const groups = {
  'Get started': ['guide', 'architecture', 'simulation', 'enterprise', 'install'],
  'Infrastructure': ['containers', 'worker', 'control-plane', 'fleet', 'amd', 'kubernetes', 'gateway-routing'],
  'Models': ['model-support', 'recipes', 'qwen4', 'documents', 'multi-model', 'quality', 'tuning'],
  'Access and sales': ['auth', 'distribution', 'offers', 'rollouts', 'video-jobs'],
  'Operations': ['acceptance', 'site', 'load-testing', 'capacity', 'platform', 'security', 'verification'],
  'Reference': ['requirements', 'api', 'adapters', 'report'],
}
const paths = {
  guide: 'docs/README.md', architecture: 'docs/architecture.md', install: 'README.md',
  worker: 'apps/worker/README.md', offers: 'plugins/hosted/README.md',
  requirements: 'docs/product/requirements.md', api: 'src/orchestration/API.md',
  adapters: 'src/orchestration/ADAPTERS.md', report: 'SECURITY.md',
}
const pages = Object.values(groups).flat()
const files = new Map(pages.map(id => [paths[id] ?? 'docs/operations/' + id + '.md', id]))
for (const name of readdirSync(join(root, 'docs/operations'))) {
  if (name.endsWith('.md') && !files.has('docs/operations/' + name)) throw Error('Add a guide entry for ' + name)
}

const titles = {}
const ids = new Set(pages)
const links = []
const text = node => node.type === 'text' ? node.value : (node.children || []).map(text).join('')
function compile([file, page]) {
  function prepare(node) {
    const attrs = node.properties
    if (/^h[1-6]$/.test(node.tagName)) {
      const title = text(node)
      if (node.tagName === 'h1') titles[page] = title
      const slug = title.toLowerCase().replace(/[^\p{L}\p{N}_ -]/gu, '').replaceAll(' ', '-')
      attrs.id = page + '--' + slug
      if (ids.has(attrs.id)) throw Error('Duplicate heading in ' + file + ' — ' + title)
      ids.add(attrs.id)
    }
    if (node.tagName === 'a' && !/^[a-z]+:/i.test(attrs.href)) {
      const [path, anchor] = attrs.href.split('#')
      const target = path ? join(dirname(file), decodeURIComponent(path)) : file
      if (target.startsWith('..') || !existsSync(join(root, target))) throw Error(file + ' links to ' + target)
      if (files.has(target)) {
        const id = files.get(target) + (anchor ? '--' + anchor : '')
        links.push({ file, id })
        attrs.href = '#' + id
      } else {
        attrs.href = repo + target + (anchor ? '#' + anchor : '')
      }
    }
    node.children?.forEach(prepare)
  }
  // Keep the guide self-contained, with GitHub handling the optional sequence diagram.
  const source = read(file)
    .replace(/<details>\s*<summary>(.*?)<\/summary>/g, '### $1')
    .replace(/```mermaid[\s\S]*?```/g, '[View the sequence diagram on GitHub](' + repo + file + ')')
  const html = renderToStaticMarkup(h(Markdown, {
    remarkPlugins: [gfm], rehypePlugins: [() => prepare], skipHtml: true,
    components: { img: ({src, alt}) => h('img', {src: svg(join(dirname(file), src)), alt}) },
  }, page === 'install' ? '# Install and send a request\n\n' + source : source))
  if (!titles[page]) throw Error('Missing title in ' + file)
  return '<article id="' + page + '" tabindex="-1">' + html + '</article>'
}

const articles = [...files].map(compile).join('\n')
for (const {file, id} of links) if (!ids.has(id)) throw Error(file + ' has a broken reference to ' + id)
const nav = Object.entries(groups).map(([label, list]) =>
  renderToStaticMarkup(h('section', {}, h('h2', {}, label),
    list.map(id => h('a', {key: id, href: '#' + id}, titles[id]))))).join('\n')
const version = JSON.parse(read('apps/dashboard/package.json')).version
const html = read('apps/dashboard/guide/index.html')
  .replace('{{logo}}', svg('apps/dashboard/public/logo.svg'))
  .replace('{{revision}}', version + ' · ' + sha.slice(0, 8))
  .replace('{{nav}}', () => nav).replace('{{articles}}', () => articles)
mkdirSync(join(root, 'dist'), {recursive: true})
writeFileSync(join(root, 'dist/InferiaLLM-guide.html'), html)
console.log('Checked ' + pages.length + ' pages and ' + links.length + ' internal links')
