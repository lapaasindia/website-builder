(() => {
  const qs = (sel, root = document) => root.querySelector(sel);
  const qsa = (sel, root = document) => Array.from(root.querySelectorAll(sel));

  // Builder JSON helpers
  const builderRoot = qs("[data-builder]");
  if (builderRoot) {
    const blocksEl = qs("[data-blocks]");
    const stateEl = qs("input[name='draft_json']");
    const propsEl = qs("[data-props]");
    const paletteEl = qs("[data-palette]");
    let selectedId = null;

    const newId = () => Math.random().toString(16).slice(2) + Date.now().toString(16);

    const readState = () => {
      try { return JSON.parse(stateEl.value || "[]"); } catch { return []; }
    };

    const writeState = (state) => {
      stateEl.value = JSON.stringify(state);
    };

    const render = () => {
      const state = readState();
      blocksEl.innerHTML = "";
      state.forEach((b) => {
        const el = document.createElement("div");
        el.className = "block";
        el.draggable = true;
        el.dataset.blockId = b.id;
        if (b.id === selectedId) el.style.outline = "2px solid rgba(34,197,94,0.55)";

        el.addEventListener("click", (e) => {
          e.stopPropagation();
          selectedId = b.id;
          render();
          renderProps();
        });

        el.addEventListener("dragstart", () => el.classList.add("dragging"));
        el.addEventListener("dragend", () => el.classList.remove("dragging"));

        const head = document.createElement("div");
        head.className = "block-head";
        head.innerHTML = `<div class="block-type">${b.type}</div><div class="handle" title="Drag to reorder">⋮⋮</div>`;

        const body = document.createElement("div");
        body.className = "small";
        body.style.marginTop = "8px";
        body.textContent = previewText(b);

        const actions = document.createElement("div");
        actions.className = "row";
        actions.style.justifyContent = "flex-end";
        actions.innerHTML = `<button type="button" class="btn ghost" data-del="${b.id}">Remove</button>`;

        actions.addEventListener("click", (e) => {
          const btn = e.target.closest("[data-del]");
          if (!btn) return;
          const id = btn.getAttribute("data-del");
          const next = readState().filter((x) => x.id !== id);
          if (selectedId === id) selectedId = null;
          writeState(next);
          render();
          renderProps();
        });

        el.appendChild(head);
        el.appendChild(body);
        el.appendChild(actions);
        blocksEl.appendChild(el);
      });
    };

    const previewText = (b) => {
      const t = (s) => (s || "").toString().slice(0, 110);
      switch (b.type) {
        case "hero": return t(b.props?.headline || "Hero");
        case "text": return t(b.props?.text || "Text");
        case "cta": return t(b.props?.button_text || "CTA");
        case "image": return t(b.props?.url || "Image URL");
        case "gallery": return `${(b.props?.urls || []).length} images`;
        case "products": return "Product grid (dynamic)";
        case "services": return "Service list (dynamic)";
        case "contact": return "Contact form";
        case "reviews": return "Reviews (dynamic)";
        case "faq": return `${(b.props?.items || []).length} FAQs`;
        case "testimonials": return `${(b.props?.items || []).length} testimonials`;
        case "map": return "Map block";
        case "footer": return t(b.props?.text || "Footer");
        default: return "Block";
      }
    };

    const renderProps = () => {
      const state = readState();
      const block = state.find((b) => b.id === selectedId);
      if (!block) {
        propsEl.innerHTML = `<div class="small">Select a block to edit its settings.</div>`;
        return;
      }
      propsEl.innerHTML = "";
      const title = document.createElement("div");
      title.className = "h3";
      title.textContent = "Block settings";
      propsEl.appendChild(title);

      const form = document.createElement("div");
      form.appendChild(field("Type", block.type, true));

      const update = (patch) => {
        const next = state.map((b) => (b.id === selectedId ? { ...b, props: { ...(b.props || {}), ...patch } } : b));
        writeState(next);
        render();
      };

      const addArrayItem = (key, value) => {
        const arr = Array.isArray(block.props?.[key]) ? block.props[key].slice() : [];
        arr.push(value);
        update({ [key]: arr });
      };

      const setArray = (key, arr) => update({ [key]: arr });

      switch (block.type) {
        case "hero":
          form.appendChild(textInput("Headline", block.props?.headline || "", (v) => update({ headline: v })));
          form.appendChild(textInput("Subtext", block.props?.subtext || "", (v) => update({ subtext: v })));
          form.appendChild(textInput("Button text", block.props?.button_text || "Enquire", (v) => update({ button_text: v })));
          form.appendChild(textInput("Button link", block.props?.button_href || "#contact", (v) => update({ button_href: v })));
          form.appendChild(textInput("Hero image URL", block.props?.image_url || "", (v) => update({ image_url: v })));
          break;
        case "text":
          form.appendChild(textArea("Text", block.props?.text || "", (v) => update({ text: v })));
          break;
        case "cta":
          form.appendChild(textInput("Title", block.props?.title || "", (v) => update({ title: v })));
          form.appendChild(textArea("Text", block.props?.text || "", (v) => update({ text: v })));
          form.appendChild(textInput("Button text", block.props?.button_text || "Contact", (v) => update({ button_text: v })));
          form.appendChild(textInput("Button link", block.props?.button_href || "#contact", (v) => update({ button_href: v })));
          break;
        case "image":
          form.appendChild(textInput("Image URL", block.props?.url || "", (v) => update({ url: v })));
          form.appendChild(textInput("Alt text", block.props?.alt || "", (v) => update({ alt: v })));
          break;
        case "gallery":
          form.appendChild(textArea("Image URLs (one per line)", (block.props?.urls || []).join("\n"), (v) => {
            const urls = v.split("\n").map((x) => x.trim()).filter(Boolean);
            setArray("urls", urls);
          }));
          break;
        case "faq":
          form.appendChild(textArea("FAQs (format: Q|A per line)", ((block.props?.items || []).map((x) => `${x.q || ""}|${x.a || ""}`)).join("\n"), (v) => {
            const items = v.split("\n").map((line) => {
              const [q, a] = line.split("|");
              if (!q && !a) return null;
              return { q: (q || "").trim(), a: (a || "").trim() };
            }).filter(Boolean);
            update({ items });
          }));
          break;
        case "testimonials":
          form.appendChild(textArea("Testimonials (format: Name|Quote per line)", ((block.props?.items || []).map((x) => `${x.name || ""}|${x.quote || ""}`)).join("\n"), (v) => {
            const items = v.split("\n").map((line) => {
              const [name, quote] = line.split("|");
              if (!name && !quote) return null;
              return { name: (name || "").trim(), quote: (quote || "").trim() };
            }).filter(Boolean);
            update({ items });
          }));
          break;
          form.appendChild(textArea("Footer text", block.props?.text || "", (v) => update({ text: v })));
          break;
        default:
          form.appendChild(field("Note", "This block has no specific settings.", true));
      }

      form.appendChild(document.createElement("hr"));
      form.appendChild(selectInput("Background", [
        { v: "", l: "Transparent" },
        { v: "var(--surface)", l: "Surface" },
        { v: "var(--surface2)", l: "Surface 2" },
        { v: "var(--bg)", l: "Main BG" }
      ], block.props?.bgcolor || "", (v) => update({ bgcolor: v })));

      propsEl.appendChild(form);
    };

    const field = (label, value, mono = false) => {
      const wrap = document.createElement("div");
      wrap.style.margin = "10px 0";
      wrap.innerHTML = `<div class="small" style="margin-bottom:6px">${escapeHtml(label)}</div><div class="${mono ? "code" : ""}">${escapeHtml(value)}</div>`;
      return wrap;
    };
    const textInput = (label, value, onChange) => {
      const wrap = document.createElement("div");
      wrap.innerHTML = `<label>${escapeHtml(label)}<input type="text" value="${escapeAttr(value)}" /></label>`;
      wrap.querySelector("input").addEventListener("input", (e) => onChange(e.target.value));
      return wrap;
    };
    const textArea = (label, value, onChange) => {
      const wrap = document.createElement("div");
      wrap.innerHTML = `<label>${escapeHtml(label)}<textarea>${escapeHtml(value)}</textarea></label>`;
      wrap.querySelector("textarea").addEventListener("input", (e) => onChange(e.target.value));
      return wrap;
    };
    const selectInput = (label, options, value, onChange) => {
      const wrap = document.createElement("div");
      let opts = "";
      options.forEach(o => {
        const selected = o.v === value ? "selected" : "";
        opts += `<option value="${escapeAttr(o.v)}" ${selected}>${escapeHtml(o.l)}</option>`;
      });
      wrap.innerHTML = `<label>${escapeHtml(label)}<select>${opts}</select></label>`;
      wrap.querySelector("select").addEventListener("change", (e) => onChange(e.target.value));
      return wrap;
    };

    const escapeHtml = (s) => (s ?? "").toString().replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;");
    const escapeAttr = (s) => escapeHtml(s).replaceAll('"', "&quot;");

    const addBlock = (type) => {
      const state = readState();
      const base = { id: newId(), type, props: {} };
      if (type === "hero") base.props = { headline: "Your business headline", subtext: "Short description that builds trust.", button_text: "Enquire", button_href: "#contact" };
      if (type === "text") base.props = { text: "Write something about your business." };
      if (type === "cta") base.props = { title: "Ready to get started?", text: "Share your requirements and we'll call you back.", button_text: "Contact", button_href: "#contact" };
      if (type === "faq") base.props = { items: [{ q: "What are your hours?", a: "We are open 9am-6pm daily." }] };
      if (type === "testimonials") base.props = { items: [{ name: "Happy Client", quote: "Great service, highly recommend!" }] };
      if (type === "footer") base.props = { text: "© " + new Date().getFullYear() + " — All rights reserved." };
      const next = state.concat([base]);
      writeState(next);
      selectedId = base.id;
      render();
      renderProps();
    };

    if (paletteEl) {
      paletteEl.addEventListener("click", (e) => {
        const btn = e.target.closest("[data-add]");
        if (!btn) return;
        addBlock(btn.getAttribute("data-add"));
      });
    }

    // DnD reorder
    blocksEl.addEventListener("dragover", (e) => {
      e.preventDefault();
      const dragging = qs(".block.dragging");
      if (!dragging) return;
      const after = getDragAfterElement(blocksEl, e.clientY);
      if (after == null) blocksEl.appendChild(dragging);
      else blocksEl.insertBefore(dragging, after);
    });
    blocksEl.addEventListener("drop", () => {
      const order = qsa(".block", blocksEl).map((el) => el.dataset.blockId);
      const prev = readState();
      const map = new Map(prev.map((b) => [b.id, b]));
      const next = order.map((id) => map.get(id)).filter(Boolean);
      writeState(next);
      render();
      renderProps();
    });

    const getDragAfterElement = (container, y) => {
      const els = qsa(".block:not(.dragging)", container);
      let closest = { offset: Number.NEGATIVE_INFINITY, element: null };
      for (const child of els) {
        const box = child.getBoundingClientRect();
        const offset = y - box.top - box.height / 2;
        if (offset < 0 && offset > closest.offset) closest = { offset, element: child };
      }
      return closest.element;
    };

    builderRoot.addEventListener("click", () => {
      selectedId = null;
      render();
      renderProps();
    });

    render();
    renderProps();
  }
})();
