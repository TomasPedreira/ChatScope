const PAGE_DETAILS = {
  analysis: ['Workspace', 'Analisar', 'Escolhe a origem e encontra os momentos a rever.'],
  'production-cut': ['Produzir', 'Preparar o corte', 'Define o intervalo e cria os MP4.'],
  'production-results': ['Produzir', 'Resultados', 'Acompanha a produção e abre os clips guardados no PC.'],
  'production-review': ['Produzir', 'Avaliar momento', 'Guarda feedback sobre a seleção antes ou depois de produzir o clip.'],
  'settings-capture': ['Definições', 'Captura', 'Define como recolher blocos dos diretos.'],
  'settings-duration': ['Definições', 'Duração e contexto', 'Escolhe os limites e a preparação antes de cada momento.'],
  'settings-signals': ['Definições', 'Sinais e seleção', 'Ajusta os sinais usados para descobrir candidatos.'],
  'settings-image': ['Definições', 'Imagem e formato', 'Escolhe a proporção e o enquadramento do MP4.'],
  'settings-captions': ['Definições', 'Legendas', 'Configura a língua e o estilo das legendas.'],
  'settings-chat': ['Definições', 'Chat original', 'Configura o painel original e a sincronização com o vídeo.'],
};

export function initializeNavigation() {
  if (document.body.dataset.navigationReady) return;
  document.body.dataset.navigationReady = 'true';
  const panels = [...document.querySelectorAll('[data-page]')];
  const buttons = [...document.querySelectorAll('[data-page-target]')];
  const main = document.querySelector('#app-main');
  const scrollPositions = new Map();
  let settingsReturnPage = 'analysis';

  function navigate(page, moveFocus = false) {
    if (!Object.hasOwn(PAGE_DETAILS, page)) return;
    const previous = document.body.dataset.page;
    if (previous === page) return;
    if (page.startsWith('settings-') && !previous?.startsWith('settings-'))
      settingsReturnPage = previous?.startsWith('production-') ? previous : 'analysis';
    if (previous) scrollPositions.set(previous, main.scrollTop);
    document.body.dataset.page = page;
    for (const panel of panels) panel.classList.toggle('hidden', panel.dataset.page !== page);
    for (const button of buttons) {
      const selected = button.id === 'nav-production'
        ? page.startsWith('production-') : button.dataset.pageTarget === page;
      if (selected) button.setAttribute('aria-current', 'page');
      else button.removeAttribute('aria-current');
    }
    const [section, title, description] = PAGE_DETAILS[page];
    document.querySelector('#page-section').textContent = section;
    document.querySelector('#page-title').textContent = title;
    document.querySelector('#page-description').textContent = description;
    const backButton = document.querySelector('#back-to-task');
    const returnPage = page.startsWith('settings-') ? settingsReturnPage : 'analysis';
    backButton.dataset.pageTarget = returnPage;
    backButton.textContent = {
      analysis: 'Voltar à análise', 'production-cut': 'Voltar ao corte',
      'production-results': 'Voltar aos resultados', 'production-review': 'Voltar à avaliação',
    }[returnPage];
    backButton.classList.toggle('hidden', page === 'analysis');
    document.querySelector('#production-submenu').classList.toggle('hidden', !page.startsWith('production-'));
    if (page.startsWith('settings-')) document.querySelector('#settings-menu').open = true;
    document.querySelector('.export-bar').classList.toggle('hidden', page !== 'analysis');
    main.scrollTop = scrollPositions.get(page) || 0;
    if (moveFocus) document.querySelector('#page-title').focus({ preventScroll: true });
  }

  for (const button of buttons) button.addEventListener('click', event => {
    navigate(button.dataset.pageTarget, event.detail === 0);
  });
  window.addEventListener('app:navigate', event => navigate(event.detail?.page));
  navigate('analysis');
}

initializeNavigation();
