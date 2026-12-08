import { initTeamConsole } from '/static/js/team-console.js?v=20261201c';

(async () => {
  await initTeamConsole();

  const mq = window.matchMedia('(max-width: 768px)');
  const detailPanel = document.getElementById('detail-panel');
  const mobileBack = document.getElementById('mobile-back-btn');

  if (mobileBack) {
    if (mq.matches) mobileBack.style.display = '';
    mobileBack.addEventListener('click', () => {
      detailPanel?.classList.remove('mobile-open');
    });
  }

  const detailContent = document.getElementById('detail-content');
  if (detailPanel && detailContent) {
    const obs = new MutationObserver(() => {
      const hasTicket = document.querySelector('.detail-header');
      if (mq.matches && hasTicket) {
        detailPanel.classList.add('mobile-open');
      }
    });
    obs.observe(detailContent, { childList: true });
  }
})();
