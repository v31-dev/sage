// @vitest-environment node
import { readdirSync, readFileSync } from 'node:fs'
import { posix } from 'node:path'
import ts from 'typescript'
import { parse } from 'vue/compiler-sfc'
import { expect, it } from 'vitest'

function script(file: string) {
  let source = readFileSync(file, 'utf8')
  if (file.endsWith('.vue')) {
    const { descriptor } = parse(source, { filename: file })
    source = [descriptor.script?.content, descriptor.scriptSetup?.content].join('\n')
  }
  return ts.createSourceFile(file, source, ts.ScriptTarget.Latest, true, ts.ScriptKind.TS)
}

const sources = new Map(
  readdirSync('src', { recursive: true, encoding: 'utf8' })
    .filter(path => /\.(vue|ts)$/.test(path) && !path.startsWith('components/ui/'))
    .map(path => [path, script('src/' + path)])
)

function visit(node: ts.Node, check: (node: ts.Node) => void) {
  check(node)
  node.forEachChild(child => visit(child, check))
}

function enclosingFunction(node: ts.Node) {
  const fn = ts.findAncestor(node, ts.isFunctionLike)
  if (fn?.name) return fn.name.getText()
  if (fn && ts.isVariableDeclaration(fn.parent)) return fn.parent.name.getText()
}

function imports(source: ts.SourceFile) {
  const names = new Map<string, string>()
  for (const statement of source.statements) {
    if (!ts.isImportDeclaration(statement)) continue
    const bindings = statement.importClause?.namedBindings
    if (bindings && ts.isNamedImports(bindings))
      for (const item of bindings.elements)
        names.set(item.name.text, item.propertyName?.text ?? item.name.text)
  }
  return names
}

function resolve(file: string, path: string) {
  const base = path.startsWith('@/') ? path.slice(2) : posix.join(posix.dirname(file), path)
  return ['', '.ts', '.vue', '/index.ts', '/index.vue']
    .map(ext => base + ext)
    .find(name => sources.has(name))
}

function owner(file: string) {
  if (file.startsWith('pages/')) return file.split('/')[1]
  if (file === 'main.ts' || file === 'App.vue' || file.startsWith('components/layout/'))
    return 'shell'
}

it('keeps page and shell components with their owners and shares widgets across features', () => {
  const parents = new Map<string, string[]>()
  const violations: string[] = []
  for (const [file, source] of sources) {
    for (const statement of source.statements) {
      if (!ts.isImportDeclaration(statement) && !ts.isExportDeclaration(statement)) continue
      const spec = statement.moduleSpecifier
      if (!spec || !ts.isStringLiteral(spec) || !/^(?:@\/|\.)/.test(spec.text)) continue
      const dependency = resolve(file, spec.text)
      if (!dependency) continue
      parents.set(dependency, [...(parents.get(dependency) ?? []), file])
      if (owner(dependency) && owner(file) !== owner(dependency) && !file.startsWith('router/'))
        violations.push(`${file} imports ${dependency}`)
    }
  }
  for (const file of sources.keys()) {
    if (!file.startsWith('components/') || !file.endsWith('.vue') || owner(file)) continue
    const roots = new Set<string>()
    const visited = new Set([file])
    for (const dependency of visited) {
      for (const parent of parents.get(dependency) ?? []) {
        const root = owner(parent)
        if (root) roots.add(root)
        else visited.add(parent)
      }
    }
    if (roots.size < 2) violations.push(`${file} used by ${[...roots].join(', ') || 'no feature'}`)
  }
  expect(violations).toEqual([])
})

it('looks up independent store subscriptions by topic, without relying on registration order', () => {
  const source = script('tests/stores/app.test.ts')
  const watchers = new Set(['watchState'])
  const violations: string[] = []
  visit(source, node => {
    if (ts.isVariableDeclaration(node) && node.initializer?.getText() === 'vi.mocked(watchState)')
      watchers.add(node.name.getText())
    if (!ts.isPropertyAccessExpression(node) || !['calls', 'lastCall'].includes(node.name.text))
      return
    const mock = node.expression
    if (
      !ts.isPropertyAccessExpression(mock) ||
      mock.name.text !== 'mock' ||
      !watchers.has(mock.expression.getText())
    )
      return
    const access = node.parent
    if (
      node.name.text === 'lastCall' ||
      ts.isElementAccessExpression(access) ||
      (ts.isPropertyAccessExpression(access) && ['at', 'pop', 'shift'].includes(access.name.text))
    ) {
      violations.push(access.getText())
      return
    }
    const assertion = ts.findAncestor(
      node,
      parent => ts.isCallExpression(parent) && parent.expression.getText() === 'expect'
    )
    if (!assertion || !ts.isPropertyAccessExpression(assertion.parent)) return
    const matcher = assertion.parent
    if (
      ['toEqual', 'toStrictEqual'].includes(matcher.name.text) &&
      ts.isCallExpression(matcher.parent) &&
      matcher.parent.arguments.some(ts.isArrayLiteralExpression) &&
      !assertion.getText().includes('.sort(')
    )
      violations.push(matcher.parent.getText())
  })
  expect(violations).toEqual([])
})

function exportedFunctions(source: ts.SourceFile) {
  const names: string[] = []
  for (const statement of source.statements) {
    if (
      !ts.canHaveModifiers(statement) ||
      !ts.getModifiers(statement)?.some(m => m.kind === ts.SyntaxKind.ExportKeyword)
    )
      continue
    if (ts.isFunctionDeclaration(statement)) names.push(statement.name?.text ?? 'default')
    if (ts.isVariableStatement(statement))
      for (const decl of statement.declarationList.declarations)
        if (
          decl.initializer &&
          (ts.isArrowFunction(decl.initializer) || ts.isFunctionExpression(decl.initializer))
        )
          names.push(decl.name.getText())
  }
  return names
}

it('exports hooks as useName from composables', () => {
  const violations: string[] = []
  for (const [file, source] of sources) {
    for (const name of exportedFunctions(source)) {
      if (file.startsWith('composables/') !== /^use[A-Z]/.test(name))
        violations.push(`${file}: ${name}`)
    }
  }
  expect(violations).toEqual([])
})

it('keeps state subscriptions with their owners and polling confined to summary and metrics', () => {
  const watchers = new Set<string>()
  const pushed = new Set<string>()
  const polling: string[] = []
  const loops: string[] = []
  for (const [file, source] of sources) {
    const aliases = imports(source)
    visit(source, node => {
      if (!ts.isCallExpression(node)) return
      const called = node.expression.getText()
      const name = aliases.get(called) ?? called
      if (name === 'watchState' || name.endsWith('.watchState')) watchers.add(file)
      const first = node.arguments[0]
      if (!first) return
      if (['usePolling', 'useWatchedState', 'watchState'].includes(name)) {
        const load =
          name === 'watchState'
            ? node.arguments[1]
            : ts.isObjectLiteralExpression(first) &&
              first.properties.find(prop => prop.name?.getText() === 'load')
        const loaders = new Set<string>()
        if (load)
          visit(load, child => {
            if (ts.isIdentifier(child)) {
              const original = aliases.get(child.text)
              if (original?.startsWith('fetch')) loaders.add(original)
            }
          })
        if (name === 'usePolling') polling.push([...loaders].sort().join(','))
        else for (const loader of loaders) pushed.add(loader)
      }
      if (
        (name === 'setTimeout' || name.endsWith('.setTimeout')) &&
        file !== 'composables/usePolling.ts'
      ) {
        const enclosing = enclosingFunction(node)
        if (enclosing)
          visit(first, child => {
            if (ts.isIdentifier(child) && child.text === enclosing) loops.push(file)
          })
      }
    })
  }
  expect(watchers).toEqual(
    new Set(['stores/app.ts', 'composables/useWatchedState.ts', 'lib/updates.ts'])
  )
  expect(polling.filter(load => pushed.has(load))).toEqual([])
  expect(polling.sort()).toEqual([
    'fetchApplicationMetrics',
    'fetchHomeSummary',
    'fetchWorkerMetrics',
  ])
  expect(loops).toEqual([])
})

it('gives every transport call a response type and a named API export', () => {
  const violations: string[] = []
  for (const [file, source] of sources) {
    if (!file.startsWith('services/api/')) continue
    const names = exportedFunctions(source)
    const aliases = imports(source)
    visit(source, node => {
      if (!ts.isCallExpression(node) || aliases.get(node.expression.getText()) !== 'request') return
      const name = enclosingFunction(node)
      if (!name || !names.includes(name) || !node.typeArguments?.length)
        violations.push(`${file}: ${node.getText()}`)
    })
  }
  expect(violations).toEqual([])
})
