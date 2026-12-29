  (function () {
    let usernameInput = document.getElementById('username');
    if (!usernameInput){
        usernameInput = document.getElementById('teacher-username');
    }
    const tip = document.getElementById('username-tip');

    function showTip() {
      tip.classList.add('is-visible');
      tip.setAttribute('aria-hidden', 'false');
    }
    function hideTip() {
      tip.classList.remove('is-visible');
      tip.setAttribute('aria-hidden', 'true');
    }

    usernameInput.addEventListener('focus', showTip);
    usernameInput.addEventListener('blur', hideTip);

    // 当用户点击提示框自身时不影响（比如复制文本）
    tip.addEventListener('mousedown', e => e.preventDefault());

    // 可选：输入时也显示（防止因某些浏览器失焦导致闪烁）
    usernameInput.addEventListener('input', () => {
      if (document.activeElement === usernameInput) showTip();
    });
  })();