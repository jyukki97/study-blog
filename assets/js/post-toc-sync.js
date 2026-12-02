// 단일 포스트 페이지 UX 보강
// - 데스크톱 TOC active sync / 모바일 TOC 제공
// - 읽기 진행률 바
// - 집중 모드 토글

document.addEventListener('DOMContentLoaded', function () {
  const mobileBreakpoint = 768;
  const tocSidebar = document.querySelector('.toc-sidebar');
  const tocLinks = document.querySelectorAll('.toc a');
  const headings = document.querySelectorAll(
    '.post-content h1[id], .post-content h2[id], .post-content h3[id], .post-content h4[id], .post-content h5[id], .post-content h6[id]'
  );

  const progressBar = document.getElementById('reading-progress-bar');
  const focusButton = document.getElementById('focus-mode-toggle');

  // --- 모바일 TOC ---
  // 단일 글 번들 안에서만 실행해 목록·검색 페이지의 불필요한 인라인 JS를 없앤다.
  function syncMobileTOC() {
    const existingMobileTOC = document.querySelector('.mobile-toc');

    if (window.innerWidth > mobileBreakpoint) {
      existingMobileTOC?.remove();
      return;
    }

    const tocElement = document.querySelector('.toc');
    const tocInner = document.querySelector('.toc .inner');
    const postContent = document.querySelector('.post-content');
    if (existingMobileTOC || !postContent || (!tocInner && !tocElement)) return;

    const details = document.createElement('details');
    details.className = 'mobile-toc';

    const summary = document.createElement('summary');
    summary.textContent = '목차';
    details.appendChild(summary);

    if (tocInner) {
      details.appendChild(tocInner.cloneNode(true));
    } else {
      const wrapper = document.createElement('div');
      wrapper.className = 'inner';
      wrapper.appendChild(tocElement.cloneNode(true));
      details.appendChild(wrapper);
    }

    postContent.before(details);
  }

  syncMobileTOC();
  let mobileTOCResizeTimer;
  window.addEventListener('resize', function () {
    clearTimeout(mobileTOCResizeTimer);
    mobileTOCResizeTimer = setTimeout(syncMobileTOC, 100);
  }, { passive: true });

  // --- 집중 모드 ---
  const focusStorageKey = 'study-blog-focus-mode';

  function applyFocusMode(enabled) {
    document.body.classList.toggle('focus-mode', enabled);
    if (focusButton) {
      focusButton.setAttribute('aria-pressed', String(enabled));
      focusButton.textContent = enabled ? '집중 모드 ON' : '집중 모드';
    }
  }

  if (focusButton) {
    let saved = false;
    try {
      saved = localStorage.getItem(focusStorageKey) === 'on';
    } catch (_) {
      // 저장소가 차단되어도 현재 페이지의 집중 모드는 사용할 수 있다.
    }
    applyFocusMode(saved);

    focusButton.addEventListener('click', function () {
      const next = !document.body.classList.contains('focus-mode');
      applyFocusMode(next);
      try {
        localStorage.setItem(focusStorageKey, next ? 'on' : 'off');
      } catch (_) {
        // 저장할 수 없는 환경에서는 현재 페이지에만 설정을 적용한다.
      }
    });
  }

  // --- 읽기 진행률 ---
  function updateReadingProgress() {
    if (!progressBar) return;

    const doc = document.documentElement;
    const scrollTop = window.scrollY || doc.scrollTop || 0;
    const scrollable = doc.scrollHeight - window.innerHeight;

    if (scrollable <= 0) {
      progressBar.style.width = '0%';
      return;
    }

    const percent = Math.min(100, Math.max(0, (scrollTop / scrollable) * 100));
    progressBar.style.width = `${percent}%`;
  }

  // --- TOC active sync ---
  let isScrollingToSection = false;

  if (tocLinks.length > 0) {
    tocLinks.forEach(link => {
      link.addEventListener('click', function (e) {
        e.preventDefault();
        isScrollingToSection = true;

        const href = this.getAttribute('href');
        if (!href || href.length <= 1) {
          isScrollingToSection = false;
          return;
        }

        const targetId = decodeURIComponent(href.substring(1));
        const targetElement = document.getElementById(targetId);

        if (targetElement) {
          // 기본 해시 이동을 막고 헤더 높이를 보정하되, 주소의 앵커는 유지한다.
          // 그래야 새로고침·뒤로가기·링크 공유가 현재 읽는 섹션을 잃지 않는다.
          if (window.location.hash !== href) {
            window.history.pushState(null, '', href);
          }
          if (!targetElement.hasAttribute('tabindex')) {
            targetElement.setAttribute('tabindex', '-1');
          }
          window.scrollTo({
            top: targetElement.offsetTop - 100,
            behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth'
          });
          targetElement.focus({ preventScroll: true });
        }

        setTimeout(() => {
          isScrollingToSection = false;
        }, 900);
      });
    });
  }

  function updateTOC() {
    if (!tocSidebar || tocLinks.length === 0 || headings.length === 0) return;
    if (isScrollingToSection) return;

    const scrollPosition = window.scrollY + 150;
    const windowHeight = window.innerHeight;
    const documentHeight = document.documentElement.scrollHeight;
    const isNearBottom = (window.scrollY + windowHeight) >= (documentHeight - 100);

    let currentHeading = null;

    if (isNearBottom) {
      currentHeading = headings[headings.length - 1];
    } else {
      for (let i = headings.length - 1; i >= 0; i--) {
        if (headings[i].offsetTop <= scrollPosition) {
          currentHeading = headings[i];
          break;
        }
      }
    }

    tocLinks.forEach(link => link.classList.remove('active'));
    if (!currentHeading) return;

    const currentId = currentHeading.getAttribute('id');
    let activeLink = null;

    for (const link of tocLinks) {
      const href = link.getAttribute('href');
      if (!href) continue;

      const linkId = href.substring(1);
      const decodedLinkId = decodeURIComponent(linkId);

      if (decodedLinkId === currentId || linkId === currentId) {
        activeLink = link;
        break;
      }
    }

    if (!activeLink) return;

    // 색상만 바꾸면 보조기술 사용자는 현재 읽는 위치를 알 수 없다.
    // aria-current는 스크롤 동기화로 선택된 목차 항목을 문서 내 현재 위치로 알린다.
    tocLinks.forEach(link => {
      link.classList.toggle('active', link === activeLink);
      link.toggleAttribute('aria-current', link === activeLink);
    });

    let linkOffsetTop = 0;
    let element = activeLink;
    while (element && element !== tocSidebar) {
      linkOffsetTop += element.offsetTop;
      element = element.offsetParent;
    }

    let centerPosition = linkOffsetTop - (tocSidebar.clientHeight / 2) + (activeLink.offsetHeight / 2);
    const maxScroll = tocSidebar.scrollHeight - tocSidebar.clientHeight;
    centerPosition = Math.max(0, Math.min(centerPosition, maxScroll));

    if (Math.abs(tocSidebar.scrollTop - centerPosition) > 20) {
      tocSidebar.scrollTo({ top: centerPosition, behavior: 'smooth' });
    }
  }

  let ticking = false;
  function onScrollFrame() {
    updateReadingProgress();
    updateTOC();
    ticking = false;
  }

  window.addEventListener('scroll', function () {
    if (!ticking) {
      window.requestAnimationFrame(onScrollFrame);
      ticking = true;
    }
  }, { passive: true });

  updateReadingProgress();
  updateTOC();
});
