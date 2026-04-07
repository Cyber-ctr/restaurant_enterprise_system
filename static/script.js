document.addEventListener('DOMContentLoaded', () => {
  const tables = document.querySelectorAll('table');
  tables.forEach(table => {
    const rows = table.querySelectorAll('tbody tr');
    rows.forEach(row => {
      row.addEventListener('mouseenter', () => row.style.background = 'rgba(255,255,255,.03)');
      row.addEventListener('mouseleave', () => row.style.background = '');
    });
  });
});
