'use strict';

const one = (selector, root = document) => root.querySelector(selector);
const all = (selector, root = document) => [...root.querySelectorAll(selector)];

const retryNotice = one('[data-retry-after]');
if (retryNotice) {
    const deadline = Date.now() + Number(retryNotice.dataset.retryAfter) * 1000;
    const timer = setInterval(() => {
        const left = Math.ceil((deadline - Date.now()) / 1000);
        if (left <= 0) {
            clearInterval(timer);
            retryNotice.textContent = 'You can try again now.';
        } else {
            retryNotice.textContent = 'Try again in ' + left + (left === 1 ? ' second.' : ' seconds.');
        }
    }, 1000);
}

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
    if (input.multiple) {
        const message = one('.pick-label', label);
        const initial = message.textContent;
        input.onchange = () => {
            const count = input.files.length;
            message.textContent = count > 1 ? count + ' photos selected' : input.files[0]?.name || initial;
        };
    } else {
        setupSelfie(input);
    }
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
            input.value = '';
            input.onchange();
            one('#selfie-status').textContent = 'Drop just one selfie.';
            return;
        }
        input.files = files;
        input.onchange();
    };
    form.onsubmit = event => {
        if (form.dataset.direct) {
            event.preventDefault();
            uploadDirect(form, input);
            return;
        }
        const button = one('button[type=submit]', form);
        button.textContent = form.dataset.busy;
        button.disabled = true;
    };
});

function setupSelfie(input) {
    const preview = one('.selfie-preview');
    const image = one('img', preview);
    const status = one('#selfie-status');
    const submit = one('button[type=submit]', input.form);
    const take = one('#take-selfie');
    const native = one('#native-camera');
    const dialog = one('#selfie-camera');
    const video = one('video', dialog);
    const capture = one('#capture-selfie');

    function showError(message) {
        status.classList.add('error');
        status.textContent = message;
    }

    // Every source uses the same required field. Only the search button submits it.
    input.onchange = () => {
        const file = input.files[0];
        if (image.src) URL.revokeObjectURL(image.src);
        image.removeAttribute('src');
        preview.hidden = submit.disabled = !file;
        status.classList.remove('error');
        status.textContent = file?.name || '';
        if (file) image.src = URL.createObjectURL(file);
    };
    input.onchange();
    one('#clear-selfie').onclick = () => {
        input.value = '';
        input.onchange();
        input.focus();
    };
    take.hidden = false;

    // Older mobile browsers can open their built-in front camera instead.
    if (!navigator.mediaDevices?.getUserMedia || !dialog.showModal || !window.DataTransfer) {
        take.onclick = () => {
            if ('capture' in native) native.click();
            else showError('Camera unavailable. Open GrabPic over HTTPS or choose from your gallery.');
        };
        native.onchange = () => {
            if (!native.files.length) return;
            input.files = native.files;
            input.onchange();
            native.value = '';
        };
        return;
    }

    let session = 0;
    function stopCamera() {
        session++;
        video.srcObject?.getTracks().forEach(track => track.stop());
        video.srcObject = null;
        capture.disabled = true;
    }
    dialog.onclose = stopCamera;
    window.addEventListener('pagehide', () => {
        dialog.close();
        stopCamera();
    });
    video.onplaying = () => { capture.disabled = !video.videoWidth; };
    take.onclick = async () => {
        const current = ++session;
        dialog.showModal();
        try {
            const stream = await navigator.mediaDevices.getUserMedia({
                video: {facingMode: {ideal: 'user'}}, audio: false
            });
            // Permission may resolve after the user has already closed the dialog.
            if (!dialog.open || session !== current) {
                stream.getTracks().forEach(track => track.stop());
                return;
            }
            stream.getVideoTracks()[0].onended = () => {
                if (current !== session) return;
                dialog.close();
                showError('Camera stopped. Try again or choose from your gallery.');
            };
            video.srcObject = stream;
            await video.play();
        } catch (error) {
            if (!dialog.open || session !== current) return;
            dialog.close();
            showError(error.name === 'NotAllowedError'
                ? 'Allow camera access in your browser or choose from your gallery.'
                : 'Couldn’t open the camera. Try again or choose from your gallery.');
        }
    };

    capture.onclick = () => {
        const current = session;
        const canvas = document.createElement('canvas');
        canvas.width = video.videoWidth;
        canvas.height = video.videoHeight;
        capture.disabled = true;
        const context = canvas.getContext('2d');
        if (!context || !canvas.width || !canvas.height) {
            dialog.close();
            return showError('Camera unavailable. Try again or choose from your gallery.');
        }
        context.drawImage(video, 0, 0);
        canvas.toBlob(blob => {
            if (!dialog.open || session !== current) return;
            dialog.close();
            if (!blob) return showError('Couldn’t capture a photo. Try again or choose from your gallery.');
            const files = new DataTransfer();
            files.items.add(new File([blob], 'selfie.jpg', {type: 'image/jpeg'}));
            input.files = files.files;
            input.onchange();
        }, 'image/jpeg', 0.92);
    };
}

const tiles = () => all('.tile:not([hidden])').filter(tile => !tile.closest('details:not([open])'));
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

// Acquire signed URLs only for nearby images with a free transfer slot.
// A failed image does not hold up the queue or require reloading the page.
function loadGalleryPreviews(images) {
    const waiting = new Set();
    let running = 0;
    const observer = 'IntersectionObserver' in window
        ? new IntersectionObserver(entries => {
            for (const e of entries) {
                if (e.isIntersecting) waiting.add(e.target);
                else waiting.delete(e.target);
            }
            pump();
        }, {rootMargin: '450px 0px'}) : null;

    function pump() {
        while (waiting.size && running < 3) {
            const image = waiting.values().next().value;
            waiting.delete(image);
            observer?.unobserve(image);
            running++;
            const finish = ok => {
                clearTimeout(timeout);
                image.onload = image.onerror = null;
                running--;
                if (!ok) {
                    image.removeAttribute('src');
                    const tries = Number(image.dataset.tries || 0);
                    if (tries < 2) {
                        image.dataset.tries = String(tries + 1);
                        setTimeout(() => schedule(image), 1500 * (tries + 1));
                    } else {
                        const button = one('.retry-preview', image.closest('.tile') || image.parentElement);
                        if (button) {
                            button.hidden = false;
                            button.onclick = () => {
                                button.hidden = true;
                                image.dataset.tries = '0';
                                schedule(image);
                            };
                        }
                    }
                }
                pump();
            };
            const timeout = setTimeout(() => finish(false), 60000);
            image.onload = () => finish(true);
            image.onerror = () => finish(false);
            image.src = image.dataset.preview;
        }
    }
    function schedule(image) {
        if (observer) observer.observe(image);
        else { waiting.add(image); pump(); }
    }
    images.forEach(schedule);
}
loadGalleryPreviews(all('img[data-preview]'));

const viewer = one('#viewer');
if (viewer) {
    let current = 0;
    const show = index => {
        const items = tiles();
        current = (index + items.length) % items.length;
        const tile = items[current];
        const image = one('img', tile);
        one('#focused').src = one('.open-photo', tile).href;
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

// Only metadata goes through the app. Presigned URLs stay in this function.
async function uploadDirect(form, input) {
    const button = one('button[type=submit]', form);
    if (button.disabled || !input.files.length) return;
    const status = one('[data-progress]', form);
    const files = [...input.files];
    const endpoint = form.dataset.direct;
    const failed = [];
    const queue = files.values();
    let completed = 0;
    button.disabled = input.disabled = true;
    status.hidden = false;
    async function post(path, data) {
        // A 429 means the app rejected this step before running it. Retry only
        // that POST, never the R2 transfer or an ambiguous network failure.
        const deadline = Date.now() + 60000;
        for (;;) {
            const response = await fetch(path, {
                method: 'POST', redirect: 'error', credentials: 'same-origin',
                headers: {'Content-Type': 'application/json', 'Accept': 'application/json'},
                body: JSON.stringify(data)
            });
            if (response.ok) return response.json();
            if (response.status !== 429) throw new Error('Request rejected');
            const seconds = Number(response.headers.get('Retry-After'));
            if (!Number.isInteger(seconds) || seconds < 1 || Date.now() + seconds * 1000 > deadline) {
                throw new Error('Upload limit reached');
            }
            status.textContent = 'Upload paused. Retrying in ' + seconds + 's…';
            await new Promise(resolve => setTimeout(resolve, seconds * 1000));
        }
    }
    status.textContent = 'Uploading ' + files.length + ' photos…';
    async function send(file) {
        try {
            const ticket = await post(endpoint, {
                filename: file.name, content_type: file.type, size: file.size
            });
            const put = await fetch(ticket.url, {
                method: 'PUT', body: file, credentials: 'omit', redirect: 'error',
                referrerPolicy: 'no-referrer',
                headers: {'Content-Type': file.type, 'If-None-Match': '*'}
            });
            if (!put.ok) throw new Error('Upload failed');
            await post(endpoint + '/' + ticket.id + '/complete', {});
        } catch {
            failed.push(file.name);
        }
        status.textContent = (++completed) + ' of ' + files.length + ' processed';
    }
    // Three simultaneous uploads keep the browser responsive on larger albums.
    async function worker() {
        for (const file of queue) await send(file);
    }
    await Promise.all(Array.from({length: Math.min(3, files.length)}, worker));
    if (!failed.length) {
        location.assign(form.action + '?uploaded=' + files.length);
        return;
    }
    status.textContent = (files.length - failed.length) + ' confirmed. Could not confirm: ' +
        failed.join(', ') + '. Refresh the album before retrying. Check file type, size and connection.';
    input.value = '';
    input.onchange();
    button.disabled = input.disabled = false;
}
