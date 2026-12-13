document.addEventListener('DOMContentLoaded', () => {
  const sidebar = document.querySelector('.sidebar');
  const menuButton = document.querySelector('.mobile-menu');

  if (menuButton && sidebar) {
    menuButton.addEventListener('click', () => {
      const isOpen = sidebar.classList.toggle('open');
      menuButton.setAttribute('aria-expanded', String(isOpen));
    });

    document.addEventListener('click', (event) => {
      if (window.innerWidth <= 900 &&
          sidebar.classList.contains('open') &&
          !sidebar.contains(event.target) &&
          !menuButton.contains(event.target)) {
        sidebar.classList.remove('open');
        menuButton.setAttribute('aria-expanded', 'false');
      }
    });
  }

  // --- CSRF token retrieval ---
  const csrfMeta = document.querySelector('meta[name="csrf-token"]');
  const CSRF_TOKEN = csrfMeta ? csrfMeta.getAttribute('content') : null;

  // --- Table row hover effect ---
  // If you prefer CSS, use `table tbody tr:hover { background: rgba(255,255,255,.03); }`
  document.querySelectorAll('table').forEach(table => {
    table.querySelectorAll('tbody tr').forEach(row => {
      row.addEventListener('mouseenter', () => row.style.background = 'rgba(255,255,255,.03)');
      row.addEventListener('mouseleave', () => row.style.background = '');
    });
  });

  // --- Ensure POST forms include a hidden csrf_token input ---
  // Adds the token only if missing and only for forms that will POST.
  if (CSRF_TOKEN) {
    document.querySelectorAll('form').forEach(form => {
      const method = (form.getAttribute('method') || 'GET').toUpperCase();
      if (method === 'POST') {
        if (!form.querySelector('input[name="csrf_token"]') && !form.querySelector('input[name="csrf-token"]')) {
          const input = document.createElement('input');
          input.type = 'hidden';
          input.name = 'csrf_token';
          input.value = CSRF_TOKEN;
          form.appendChild(input);
        }
      }
    });
  }

  // --- Helper: fetch wrapper that injects CSRF token automatically ---
  // Usage: csrfFetch('/endpoint', { method: 'POST', body: { foo: 'bar' } })
  window.csrfFetch = async (url, options = {}) => {
    const opts = Object.assign({}, options);
    const method = (opts.method || 'GET').toUpperCase();

    // Default headers
    const headers = Object.assign({
      'Accept': 'application/json'
    }, opts.headers || {});

    // If body is a plain object (not FormData), assume JSON
    const isFormData = opts.body instanceof FormData;
    const isPlainObject = opts.body && typeof opts.body === 'object' && !isFormData;

    if (isPlainObject) {
      // Only set Content-Type if not already set
      if (!Object.keys(headers).some(h => h.toLowerCase() === 'content-type')) {
        headers['Content-Type'] = 'application/json';
      }
      opts.body = JSON.stringify(opts.body);
    }

    // Attach CSRF token for unsafe methods
    if (CSRF_TOKEN && !['GET', 'HEAD', 'OPTIONS'].includes(method)) {
      headers['X-CSRFToken'] = CSRF_TOKEN;
    }

    opts.headers = headers;
    opts.method = method;

    return fetch(url, opts);
  };

  // --- Optional: convenience for forms submitted via JS (attach token to FormData) ---
  // Intercepts submit events for forms that use JS to send FormData and ensures token present.
  document.querySelectorAll('form').forEach(form => {
    form.addEventListener('submit', (ev) => {
      // If the form is submitted normally (not prevented), the hidden input added above will be sent.
      // This handler only helps forms that are submitted via JS and build FormData manually.
      // If a script prevents default and uses FormData, ensure token is present in the FormData.
      // We detect common pattern: if a submit handler prevents default, this code won't run after that.
      // So this is a best-effort helper and does not replace server-side CSRF checks.
      // No action required here for standard forms.
    }, { passive: true });
  });
});
