'use strict';
// A small DOM stand-in for Node tests of static/js/character-creator.js (no
// jsdom in this repo). It covers what that file uses: elements with
// attributes, dataset, classList, textContent, tree edits (append, insertBefore,
// replaceWith, remove, replaceChildren), querySelector(All) with simple
// selectors (tag, #id, .class, [attr], [attr="v"], [attr^="v"], descendant
// combinator), closest(), contains(), events, click() and focus().
// document.activeElement falls back to <body> when the focused element leaves
// the document, as in a browser.

const kebab = key => key.replace(/[A-Z]/g, m => '-' + m.toLowerCase());

function parseCompound(text) {
  const out = { tag: null, id: null, classes: [], attrs: [] };
  const re = /^([a-zA-Z][\w-]*)|#([\w-]+)|\.([\w-]+)|\[([\w-]+)(?:(\^?=)"([^"]*)")?\]/g;
  let m, at = 0;
  while ((m = re.exec(text)) && m.index === at) {
    at = re.lastIndex;
    if (m[1]) out.tag = m[1].toUpperCase();
    else if (m[2]) out.id = m[2];
    else if (m[3]) out.classes.push(m[3]);
    else out.attrs.push({ name: m[4], op: m[5] || null, value: m[6] });
    if (re.lastIndex === text.length) break;
  }
  if (at !== text.length) throw new Error('dom.js: unsupported selector part "' + text + '"');
  return out;
}
function parseSelector(selector) {
  return selector.trim().split(/\s+/).map(parseCompound);
}
function matchesCompound(el, c) {
  if (c.tag && el.tagName !== c.tag) return false;
  if (c.id && el.id !== c.id) return false;
  for (const cls of c.classes) if (!el.classList.contains(cls)) return false;
  for (const a of c.attrs) {
    const v = el.getAttribute(a.name);
    if (v === null) return false;
    if (a.op === '=' && v !== a.value) return false;
    if (a.op === '^=' && !v.startsWith(a.value)) return false;
  }
  return true;
}
function matches(el, parts) {
  if (!matchesCompound(el, parts[parts.length - 1])) return false;
  let i = parts.length - 2;
  let node = el.parentNode;
  while (i >= 0 && node && node.tagName) {
    if (matchesCompound(node, parts[i])) i--;
    node = node.parentNode;
  }
  return i < 0;
}

function createDocument() {
  const doc = {};
  let active = null;

  class Element {
    constructor(tag) {
      this.tagName = String(tag).toUpperCase();
      this.children = [];
      this.parentNode = null;
      this.ownerDocument = doc;
      this._attrs = new Map();
      this._text = '';
      this._listeners = [];
      this.style = {};
      this.disabled = false;
      this.checked = false;
      this.value = '';
      this.files = null;
      const self = this;
      this.dataset = new Proxy({}, {
        get: (t, k) => (typeof k === 'string' ? (self.getAttribute('data-' + kebab(k)) ?? undefined) : undefined),
        set: (t, k, v) => { self.setAttribute('data-' + kebab(k), String(v)); return true; },
        deleteProperty: (t, k) => { self._attrs.delete('data-' + kebab(k)); return true; }
      });
      this.classList = {
        _list: () => (self.getAttribute('class') || '').split(/\s+/).filter(Boolean),
        contains: c => self.classList._list().includes(c),
        add: (...cs) => { const l = self.classList._list(); for (const c of cs) if (!l.includes(c)) l.push(c); self.setAttribute('class', l.join(' ')); },
        remove: (...cs) => { self.setAttribute('class', self.classList._list().filter(c => !cs.includes(c)).join(' ')); },
        toggle: (c, force) => {
          const on = force === undefined ? !self.classList.contains(c) : !!force;
          if (on) self.classList.add(c); else self.classList.remove(c);
          return on;
        }
      };
    }
    get id() { return this.getAttribute('id') || ''; }
    set id(v) { this.setAttribute('id', v); }
    get className() { return this.getAttribute('class') || ''; }
    set className(v) { this.setAttribute('class', v); }
    get type() { return this.getAttribute('type') || ''; }
    set type(v) { this.setAttribute('type', v); }
    get href() { return this.getAttribute('href') || ''; }
    set href(v) { this.setAttribute('href', v); }
    setAttribute(name, value) { this._attrs.set(String(name), String(value)); }
    getAttribute(name) { return this._attrs.has(name) ? this._attrs.get(name) : null; }
    removeAttribute(name) { this._attrs.delete(name); }
    get textContent() { return this._text + this.children.map(c => c.textContent).join(''); }
    set textContent(v) { this._detachAll(); this._text = String(v); }
    get firstElementChild() { return this.children[0] || null; }
    get nextElementSibling() {
      const p = this.parentNode;
      if (!p) return null;
      return p.children[p.children.indexOf(this) + 1] || null;
    }
    get parentElement() { return this.parentNode && this.parentNode.tagName ? this.parentNode : null; }
    get isConnected() {
      let n = this;
      while (n.parentNode) n = n.parentNode;
      return n === doc.documentElement;
    }
    contains(node) {
      for (let n = node; n; n = n.parentNode) if (n === this) return true;
      return false;
    }
    _detachAll() { for (const c of this.children.slice()) c.remove(); }
    _adopt(node) {
      if (node.contains(this)) throw new Error('dom.js: HierarchyRequestError');
      node.remove();
      node.parentNode = this;
    }
    appendChild(node) { this._adopt(node); this.children.push(node); return node; }
    append(...nodes) { for (const n of nodes) this.appendChild(n); }
    prepend(...nodes) { for (const n of nodes.reverse()) this.insertBefore(n, this.children[0] || null); }
    insertBefore(node, ref) {
      if (ref === null || ref === undefined) return this.appendChild(node);
      if (ref.parentNode !== this) throw new Error('dom.js: NotFoundError');
      if (node === ref) return node;
      this._adopt(node);
      this.children.splice(this.children.indexOf(ref), 0, node);
      return node;
    }
    after(...nodes) {
      const p = this.parentNode;
      if (!p) return;
      let ref = this.nextElementSibling;
      for (const n of nodes) p.insertBefore(n, ref);
    }
    replaceWith(node) {
      const p = this.parentNode;
      if (!p) return;
      p.insertBefore(node, this);
      this.remove();
    }
    replaceChildren(...nodes) { this._detachAll(); this._text = ''; this.append(...nodes); }
    remove() {
      const p = this.parentNode;
      if (!p) return;
      const hadFocus = active && this.contains(active);
      p.children.splice(p.children.indexOf(this), 1);
      this.parentNode = null;
      if (hadFocus) active = null;
    }
    _descendants() {
      const out = [];
      const walk = n => { for (const c of n.children) { out.push(c); walk(c); } };
      walk(this);
      return out;
    }
    querySelectorAll(selector) {
      const parts = parseSelector(selector);
      return this._descendants().filter(el => matches(el, parts));
    }
    querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
    closest(selector) {
      const parts = parseSelector(selector);
      for (let n = this; n && n.tagName; n = n.parentNode) if (matches(n, parts)) return n;
      return null;
    }
    addEventListener(type, fn) { this._listeners.push([type, fn]); }
    removeEventListener(type, fn) { this._listeners = this._listeners.filter(([t, f]) => t !== type || f !== fn); }
    dispatchEvent(ev) {
      const event = Object.assign({ target: this, defaultPrevented: false }, ev);
      event.preventDefault = () => { event.defaultPrevented = true; };
      event.stopPropagation = () => {};
      for (const [t, fn] of this._listeners.slice()) if (t === event.type) fn(event);
      return !event.defaultPrevented;
    }
    click() { if (!this.disabled) this.dispatchEvent({ type: 'click' }); }
    focus() { if (this.isConnected && !this.disabled) active = this; }
    blur() { if (active === this) active = null; }
  }

  doc.documentElement = new Element('html');
  doc.body = new Element('body');
  doc.documentElement.appendChild(doc.body);
  doc.createElement = tag => new Element(tag);
  doc.getElementById = id => doc.documentElement.querySelectorAll('#' + id)[0] || null;
  doc.querySelectorAll = sel => doc.documentElement.querySelectorAll(sel);
  doc.querySelector = sel => doc.documentElement.querySelector(sel);
  Object.defineProperty(doc, 'activeElement', { get: () => (active && active.isConnected ? active : doc.body) });
  return doc;
}

/** An element tree from a compact spec: [tag, {id, class, ...attrs}, ...children]. */
function build(doc, spec) {
  const [tag, attrs, ...kids] = spec;
  const el = doc.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) el.setAttribute(k === 'className' ? 'class' : k, v);
  for (const k of kids) el.appendChild(build(doc, k));
  return el;
}

function createStorage() {
  const map = new Map();
  return {
    getItem: k => (map.has(k) ? map.get(k) : null),
    setItem: (k, v) => { map.set(k, String(v)); },
    removeItem: k => { map.delete(k); },
    get size() { return map.size; }
  };
}

module.exports = { createDocument, build, createStorage };
