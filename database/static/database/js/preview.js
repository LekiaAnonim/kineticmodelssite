// The preview panel (kms/templates/partials/preview_drawer.html). A link with data-preview-url
// loads that URL into the panel; data-preview-title, data-preview-kicker and data-preview-open give
// its heading and the "Open full page" link. The clicks are caught on the document, so rows that a
// page loads later (the AJAX dataset filter) preview too. A modified click opens the preview page.
(function () {
    const drawer = document.getElementById('preview-drawer');
    if (!drawer || !window.bootstrap) return;

    const body = drawer.querySelector('[data-preview-body]');
    const title = drawer.querySelector('[data-preview-title]');
    const kicker = drawer.querySelector('[data-preview-kicker]');
    const open = drawer.querySelector('[data-preview-open]');
    const steps = drawer.querySelectorAll('[data-preview-step]');
    const panel = bootstrap.Offcanvas.getOrCreateInstance(drawer);
    const cache = new Map();
    let current = null;

    function triggers() {
        return Array.from(document.querySelectorAll('[data-preview-url]'))
            .filter((link) => !drawer.contains(link));
    }

    function message(className, text, href) {
        const p = document.createElement('p');
        p.className = className;
        p.textContent = text;
        if (href) {
            const link = document.createElement('a');
            link.href = href;
            link.textContent = 'Open the full page';
            p.append(' ', link);
        }
        return p;
    }

    async function show(link) {
        const url = link.dataset.previewUrl;
        if (current) current.setAttribute('aria-expanded', 'false');
        current = link;
        link.setAttribute('aria-expanded', 'true');
        title.textContent = link.dataset.previewTitle || 'Preview';
        kicker.textContent = link.dataset.previewKicker || 'Preview';
        open.href = link.dataset.previewOpen || link.href;
        const list = triggers();
        const index = list.indexOf(link);
        steps.forEach((button) => {
            const next = index + Number(button.dataset.previewStep);
            button.disabled = index < 0 || next < 0 || next >= list.length;
        });

        body.setAttribute('aria-busy', 'true');
        body.replaceChildren(message('pv-loading', 'Loading the preview…'));
        body.firstChild.prepend(Object.assign(document.createElement('span'), {
            className: 'spinner-border spinner-border-sm', ariaHidden: 'true',
        }));
        panel.show();
        try {
            let html = cache.get(url);
            if (html === undefined) {
                const response = await fetch(url, { headers: { 'X-Requested-With': 'XMLHttpRequest' } });
                if (!response.ok) throw new Error(String(response.status));
                html = await response.text();
                cache.set(url, html);
            }
            if (current === link) {
                body.innerHTML = html;
                body.scrollTop = 0;
            }
        } catch (error) {
            if (current === link) {
                body.replaceChildren(message('pv-error', 'The preview could not be loaded.', open.href));
            }
        } finally {
            if (current === link) body.removeAttribute('aria-busy');
        }
    }

    document.addEventListener('click', (event) => {
        const link = event.target.closest('[data-preview-url]');
        if (!link || drawer.contains(link)) return;
        if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey || event.button !== 0) return;
        event.preventDefault();
        event.stopPropagation();  // a clickable row must not open its page as well
        show(link);
    }, true);

    steps.forEach((button) => button.addEventListener('click', () => {
        const list = triggers();
        const next = list[list.indexOf(current) + Number(button.dataset.previewStep)];
        if (next) {
            show(next);
            next.scrollIntoView({ block: 'nearest' });
        }
    }));

    drawer.addEventListener('hidden.bs.offcanvas', () => {
        if (current) {
            current.setAttribute('aria-expanded', 'false');
            current.focus({ preventScroll: true });
        }
    });
})();
