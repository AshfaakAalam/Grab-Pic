'use strict';

const one = (selector, root = document) => root.querySelector(selector);
const all = (selector, root = document) => [...root.querySelectorAll(selector)];

const prepare = one('#prepare');
if (prepare) {
    const token = location.hash.slice(1);
    history.replaceState(null, '', location.pathname);
    if (/^[A-Za-z0-9_-]{43}$/.test(token)) {
        prepare.elements.token.value = token;
        prepare.requestSubmit();
    } else {
        one('#opening').textContent = 'Incomplete link';
        one('#missing-link').hidden = false;
    }
}

const inviteLink = one('#invite-link');
if (inviteLink && ['localhost', '127.0.0.1', '0.0.0.0', '[::1]'].includes(new URL(inviteLink.value).hostname)) {
    one('.local-warning').hidden = false;
}

one('#copy')?.addEventListener('click', async () => {
    const input = one('#invite-link');
    const status = one('#copy-status');
    try {
        await navigator.clipboard.writeText(input.value);
        status.textContent = 'Link copied. Share it with your guests.';
    } catch {
        input.select();
        status.textContent = 'Link selected. Use Copy on your device to share it.';
    }
});

const profile = one('.profile');
if (profile) {
    document.addEventListener('click', e => {
        if (!profile.contains(e.target)) profile.open = false;
    });
    document.addEventListener('keydown', e => {
        if (e.key === 'Escape') profile.open = false;
    });
}

all('[data-open]').forEach(button => {
    button.onclick = () => document.getElementById(button.dataset.open).showModal();
});
all('[data-close]').forEach(button => button.onclick = () => button.closest('dialog').close());
all('dialog').forEach(dialog => dialog.addEventListener('click', e => {
    if (e.target !== dialog) return;
    const r = dialog.getBoundingClientRect();
    if (e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom)
        dialog.close();
}));

all('form[data-confirm]').forEach(form => {
    form.addEventListener('submit', e => {
        let prompt = form.dataset.confirm;
        if (form.id === 'delete-form') {
            const count = all('.pick input:checked').length;
            prompt = 'Permanently delete ' + count + (count === 1 ? ' photo' : ' photos') +
                     ' for everyone? This cannot be undone.';
        }
        if (!window.confirm(prompt)) e.preventDefault();
    });
});

all('form[data-busy]').forEach(form => {
    const input = one('input[type=file]', form);
    const label = input.closest('.drop');
    const message = one('.pick-label', label);
    const initial = message.textContent;
    input.onchange = () => {
        const count = input.files.length;
        message.textContent = count > 1 ? count + ' photos selected' : input.files[0]?.name || initial;
    };
    label.ondragover = event => {
        event.preventDefault();
        label.classList.add('over');
    };
    label.ondragleave = () => label.classList.remove('over');
    label.ondrop = event => {
        event.preventDefault();
        label.classList.remove('over');
        const files = event.dataTransfer.files;
        if (!files.length) return;
        if (!input.multiple && files.length !== 1) {
            message.textContent = 'Drop just one selfie.';
            input.value = '';
            return;
        }
        input.files = files;
        input.onchange();
    };
    form.onsubmit = () => {
        const button = one('button[type=submit]', form);
        button.textContent = form.dataset.busy;
        button.disabled = true;
    };
});

const tiles = () => all('.tile:not([hidden])');
const select = one('#select');
const removal = one('#delete-form');

function updateSelection() {
    const count = all('.pick input:checked').length;
    one('#selection').textContent = count + ' selected';
    const boxes = all('.tile:not([hidden]) .pick input');
    one('#select-all').textContent = count === boxes.length || count === 500 ?
        'Clear' : boxes.length > 500 ? 'Select 500' : 'Select all';
    boxes.forEach(box => box.disabled = count >= 500 && !box.checked);
    one('button[type=submit]', removal).disabled = !count;
}

function selectionMode(active) {
    if (!select) return;
    removal.hidden = !active;
    select.setAttribute('aria-pressed', String(active));
    select.lastChild.textContent = active ? ' Cancel' : ' Select';
    all('.pick').forEach(label => {
        label.hidden = !active;
        one('input', label).checked = false;
    });
    updateSelection();
}

if (select) {
    select.onclick = () => selectionMode(removal.hidden);
    all('.pick input').forEach(box => box.onchange = updateSelection);
    one('#select-all').onclick = () => {
        const boxes = all('.tile:not([hidden]) .pick input').slice(0, 500);
        const shouldSelect = boxes.some(box => !box.checked);
        boxes.forEach(box => box.checked = shouldSelect);
        updateSelection();
    };
}
all('[data-filter]').forEach(tab => tab.onclick = () => {
    all('[data-filter]').forEach(t => t.setAttribute('aria-pressed', String(tab === t)));
    all('.tile').forEach(tile => {
        tile.hidden = tab.dataset.filter === 'mine' && tile.dataset.mine !== 'yes';
    });
    selectionMode(false);
    one('#empty-filter').hidden = tiles().length > 0;
    if (select) select.hidden = !tiles().length;
});

const viewer = one('#viewer');
if (viewer) {
    let current = 0;
    const show = index => {
        const items = tiles();
        current = (index + items.length) % items.length;
        const tile = items[current];
        const image = one('img', tile);
        one('#focused').src = image.src;
        one('#focused').alt = image.alt;
        one('#filename').textContent = image.alt;
        one('#position').textContent = (current + 1) + ' / ' + items.length;
        one('#save').href = one('.download', tile).href;
        one('#prev').hidden = one('#next').hidden = items.length === 1;
    };
    all('.open-photo').forEach(anchor => anchor.onclick = event => {
        if (event.ctrlKey || event.metaKey || event.shiftKey) return;
        event.preventDefault();
        if (removal && !removal.hidden) {
            one('input', anchor.parentElement).click();
            return;
        }
        show(tiles().indexOf(anchor.parentElement));
        viewer.showModal();
    });
    one('#prev').onclick = () => show(current - 1);
    one('#next').onclick = () => show(current + 1);
    viewer.onkeydown = e => {
        if (e.key === 'ArrowLeft') show(current - 1);
        if (e.key === 'ArrowRight') show(current + 1);
    };
    let start;
    viewer.addEventListener('touchstart', e => start = e.touches[0].clientX, {passive:true});
    viewer.addEventListener('touchend', e => {
        const delta = start - e.changedTouches[0].clientX;
        if (Math.abs(delta) > 60) show(current + Math.sign(delta));
    });
}
one('#results')?.scrollIntoView({block: 'nearest'});
