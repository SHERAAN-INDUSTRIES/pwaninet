/**
 * Native App Enhancements - Capacitor-specific functionality
 * Only active when running in Capacitor native environment
 */

(function() {
    window._vasto_native_load_time = performance.now();
    console.log('[vasto-NATIVE] Script load time:', window._vasto_native_load_time.toFixed(2) + 'ms');

    function initEarly() {
        const isNative = typeof window.Capacitor !== 'undefined' ||
                       window.hasOwnProperty('Capacitor') ||
                       document.documentElement.classList.contains('is-capacitor') ||
                       document.documentElement.classList.contains('is-native-app');
        if (!isNative || window._vasto_native_ui_initialized) return;

        document.documentElement.classList.add('is-capacitor', 'is-native-app');
        if (document.body) document.body.classList.add('is-capacitor', 'is-native-app');

        const earlyInitStart = performance.now();
        console.log('[vasto-NATIVE] Early UI initialization started at:', earlyInitStart.toFixed(2) + 'ms');

        // 1. Configure Status Bar immediately for edge-to-edge
        initStatusBarEarly();

        // 2. Initialize Safe Area listeners and CSS variables (insets only, no system bar config)
        initSafeAreaEarly();

        // 3. Configure Navigation Bar immediately for current theme
        const initialTheme = document.documentElement.getAttribute('data-theme') || 'light';
        updateNavigationBarForTheme(initialTheme);

        window._vasto_native_ui_initialized = true;
        const earlyInitEnd = performance.now();
        console.log('[vasto-NATIVE] Early UI initialization complete in:', (earlyInitEnd - earlyInitStart).toFixed(2) + 'ms');
    }

    // If Capacitor or AndroidBridge is already here, init immediately
    if ((window.Capacitor && window.Capacitor.Plugins) || window.AndroidBridge || window.vastoBridge) {
        initEarly();
    } else {
        // Fallback: wait a few frames if we're in a native environment but bridge is lagging
        let attempts = 0;
        const checkBridge = setInterval(function() {
            attempts++;
            if ((window.Capacitor && window.Capacitor.Plugins) || window.AndroidBridge || window.vastoBridge || attempts > 20) {
                clearInterval(checkBridge);
                if ((window.Capacitor && window.Capacitor.Plugins) || window.AndroidBridge || window.vastoBridge) initEarly();
            }
        }, 16);
    }
})();

/**
 * Initialize Status Bar as early as possible
 */
async function initStatusBarEarly() {
    const startTime = performance.now();
    try {
        const theme = document.documentElement.getAttribute('data-theme') || 'light';
        const isLight = theme === 'light';

        // Notify AndroidBridge directly for instantaneous update
        const bridge = window.AndroidBridge || window.vastoBridge;
        if (bridge && typeof bridge.setSystemBarTheme === 'function') {
            bridge.setSystemBarTheme(isLight ? 'light' : 'dark');
        }

        if (!window.Capacitor || !window.Capacitor.Plugins || !window.Capacitor.Plugins.StatusBar) return;

        const { StatusBar } = window.Capacitor.Plugins;

        // Initial setup for edge-to-edge transparency
        await StatusBar.setOverlaysWebView({ overlay: true });
        await StatusBar.setBackgroundColor({ color: '#00000000' });

        // Initial theme style
        await StatusBar.setStyle({ style: isLight ? 'LIGHT' : 'DARK' });

        const endTime = performance.now();
        console.log('[vasto-NATIVE] StatusBar early init complete in:', (endTime - startTime).toFixed(2) + 'ms');
    } catch (e) {
        console.error('[vasto-NATIVE] Early StatusBar init failed', e);
    }
}

/**
 * Initialize Safe Area and inject CSS variables
 * Handles both native bridge events and plugin-based inset information
 */
async function initSafeAreaEarly() {
    const startTime = performance.now();
    try {
        // Function to update CSS variables from insets
        const updateInsets = (insets) => {
            if (!insets) return;
            console.log('[vasto-NATIVE] Safe Area Insets Update:', JSON.stringify(insets));
            const root = document.documentElement;
            // Some Android edge-to-edge WebViews report the navigation bar and
            // gesture region together. Keep the bottom inset useful for layout
            // while preventing an oversized system value from lifting controls
            // far above the three-button navigation bar.
            const parsedBottomInset = Number.parseFloat(insets.bottom) || 0;
            const bottomInset = Math.max(0, Math.min(parsedBottomInset, 36));
            root.classList.add('is-capacitor', 'is-native-app');
            root.style.setProperty('--vasto-safe-area-top', insets.top + 'px');
            root.style.setProperty('--vasto-safe-area-bottom', bottomInset + 'px');
            root.style.setProperty('--vasto-safe-area-left', insets.left + 'px');
            root.style.setProperty('--vasto-safe-area-right', insets.right + 'px');

            if (document.body) {
                document.body.classList.add('is-capacitor', 'is-native-app');
                document.body.style.setProperty('--vasto-safe-area-top', insets.top + 'px');
                document.body.style.setProperty('--vasto-safe-area-bottom', bottomInset + 'px');
            }

            console.log('[vasto-NATIVE] Applied CSS Variables:', {
                '--vasto-safe-area-top': root.style.getPropertyValue('--vasto-safe-area-top'),
                '--vasto-safe-area-bottom': root.style.getPropertyValue('--vasto-safe-area-bottom')
            });
        };

        // Listen for native Android bridge safe area events from MainActivity
        window.addEventListener('vasto:safe-area-changed', function(event) {
            if (event.detail) {
                updateInsets(event.detail);
            }
        });

        // Safe plugin feature-detection (for plugins that provide getSafeAreaInsets)
        if (window.Capacitor && window.Capacitor.Plugins && window.Capacitor.Plugins.SafeArea) {
            const { SafeArea } = window.Capacitor.Plugins;

            if (typeof SafeArea.getSafeAreaInsets === 'function') {
                try {
                    const result = await SafeArea.getSafeAreaInsets();
                    if (result && result.insets) {
                        updateInsets(result.insets);
                    }
                } catch (err) {
                    console.warn('[vasto-NATIVE] SafeArea.getSafeAreaInsets call failed:', err);
                }
            }

            if (typeof SafeArea.addListener === 'function') {
                try {
                    SafeArea.addListener('safeAreaChanged', (data) => {
                        if (data && data.insets) {
                            updateInsets(data.insets);
                        }
                    });
                } catch (err) {
                    console.warn('[vasto-NATIVE] SafeArea.addListener failed:', err);
                }
            }
        }

        const endTime = performance.now();
        console.log('[vasto-NATIVE] SafeArea early init complete in:', (endTime - startTime).toFixed(2) + 'ms');
    } catch (e) {
        console.error('[vasto-NATIVE] Early SafeArea init failed', e);
    }
}

// Initialize native app enhancements
function initNativeAppEnhancements() {
    const startTime = performance.now();
    const isNative = typeof window.Capacitor !== 'undefined' ||
                     window.hasOwnProperty('Capacitor') ||
                     document.documentElement.classList.contains('is-capacitor') ||
                     document.documentElement.classList.contains('is-native-app');

    // Initialize virtual keyboard (IME) viewport management for both native & mobile web/PWA
    initKeyboardManager();

    if (!isNative) return;

    document.documentElement.classList.add('is-capacitor', 'is-native-app');
    if (document.body) document.body.classList.add('is-capacitor', 'is-native-app');

    // Prevent duplicate initialization during HTMX swaps
    if (window._vasto_native_initialized) return;

    console.log('[vasto-NATIVE] DOM-dependent initialization started at:', startTime.toFixed(2) + 'ms');

    // Initialize instant button touch states
    initInstantTouchStates();

    // Initialize caching
    initCaching();

    // Initialize back button handling
    initBackNavigation();

    // Initialize deep link URL handling
    initDeepLinkNavigation();

    // Initialize native media handling
    initNativeMedia();

    // Initialize theme synchronization
    initThemeSync();

    // Initialize native app update checks
    initNativeAppUpdates();

    // Initialize native-like pull to refresh
    initPullToRefresh();

    // Initialize native push notifications (Capacitor FCM / APNS)
    initNativePush();

    window._vasto_native_initialized = true;

    const endTime = performance.now();
    console.log('[vasto-NATIVE] Native initialization fully complete in:', (endTime - startTime).toFixed(2) + 'ms');
    console.log('[vasto-NATIVE] Total time from script load:', (endTime - window._vasto_native_load_time).toFixed(2) + 'ms');
}

/**
 * Native-grade button touch states with 80ms tap-slop delay so scrolling never feels like long-pressing
 */
function initInstantTouchStates() {
    const clickableSelectors = [
        '.btn',
        '.btn-native',
        'button',
        '.nav-chip',
        '.action-icon',
        '.dropdown-item',
        '.reaction-chip',
        '[data-clickable="true"]'
    ];
    const selectorString = clickableSelectors.join(',');

    let touchTarget = null;
    let touchStartX = 0;
    let touchStartY = 0;
    let touchMoved = false;
    let activationTimer = null;

    function clearTouchFeedback() {
        if (activationTimer) {
            clearTimeout(activationTimer);
            activationTimer = null;
        }
        if (touchTarget) {
            touchTarget.classList.remove('activated');
            touchTarget = null;
        }
    }

    document.addEventListener('touchstart', function(e) {
        if (!e.touches || e.touches.length !== 1) return;
        clearTouchFeedback();
        touchTarget = e.target.closest(selectorString);
        if (touchTarget) {
            touchStartX = e.touches[0].clientX;
            touchStartY = e.touches[0].clientY;
            touchMoved = false;
            const targetRef = touchTarget;
            // 80ms tap-slop delay prevents elements from shrinking when the user starts a scroll gesture
            activationTimer = setTimeout(function() {
                activationTimer = null;
                if (touchTarget === targetRef && !touchMoved) {
                    targetRef.classList.add('activated');
                }
            }, 80);
        }
    }, { passive: true });

    document.addEventListener('touchmove', function(e) {
        if (touchTarget && e.touches && e.touches.length === 1) {
            const dx = Math.abs(e.touches[0].clientX - touchStartX);
            const dy = Math.abs(e.touches[0].clientY - touchStartY);
            if (dx > 8 || dy > 8) {
                touchMoved = true;
                clearTouchFeedback();
            }
        }
    }, { passive: true });

    window.addEventListener('scroll', function() {
        if (touchTarget) {
            touchMoved = true;
            clearTouchFeedback();
        }
    }, { capture: true, passive: true });

    document.addEventListener('touchend', function() {
        if (!touchTarget) return;
        const targetRef = touchTarget;
        const wasMoved = touchMoved;
        const hadPendingTimer = Boolean(activationTimer);
        if (activationTimer) {
            clearTimeout(activationTimer);
            activationTimer = null;
        }
        touchTarget = null;

        if (!wasMoved && hadPendingTimer) {
            // Quick tap (<80ms): show a brief, crisp visual press state without delaying navigation
            targetRef.classList.add('activated');
            setTimeout(function() {
                targetRef.classList.remove('activated');
            }, 65);
        } else {
            targetRef.classList.remove('activated');
        }
    }, { passive: true });

    document.addEventListener('touchcancel', function() {
        clearTouchFeedback();
    }, { passive: true });
}

/**
 * Sync status bar and navigation bar with current theme
 */
function initThemeSync() {
    // Setup observer for future theme changes
    const observer = new MutationObserver(function(mutations) {
        mutations.forEach(function(mutation) {
            if (mutation.type === 'attributes' && mutation.attributeName === 'data-theme') {
                const newTheme = document.documentElement.getAttribute('data-theme') || 'light';
                updateStatusBarForTheme(newTheme);
                updateNavigationBarForTheme(newTheme);
            }
        });
    });

    observer.observe(document.documentElement, {
        attributes: true,
        attributeFilter: ['data-theme']
    });

    // Initial sync
    const currentTheme = document.documentElement.getAttribute('data-theme') || 'light';
    updateStatusBarForTheme(currentTheme);
    updateNavigationBarForTheme(currentTheme);
}

/**
 * Update status bar theme
 */
async function updateStatusBarForTheme(theme) {
    try {
        if (document.body && document.body.classList.contains('reels-active')) {
            theme = 'dark';
        }
        let isLight = theme === 'light';
        if (theme !== 'dark' && theme !== 'light' && window.matchMedia) {
            isLight = !window.matchMedia('(prefers-color-scheme: dark)').matches;
        }

        // Instant synchronous native update
        const bridge = window.AndroidBridge || window.vastoBridge;
        if (bridge && typeof bridge.setSystemBarTheme === 'function') {
            bridge.setSystemBarTheme(isLight ? 'light' : 'dark');
        }

        if (window.Capacitor && window.Capacitor.Plugins && window.Capacitor.Plugins.StatusBar) {
            const { StatusBar } = window.Capacitor.Plugins;
            const style = isLight ? 'LIGHT' : 'DARK';
            await StatusBar.setStyle({ style });
            console.log('[NativeApp] StatusBar style updated to: ' + style);
        }
    } catch (error) {
        console.error('[NativeApp] Failed to update status bar:', error);
    }
}

/**
 * Update navigation bar theme
 * Communicates with MainActivity via AndroidBridge to set navigation bar icon contrast
 */
async function updateNavigationBarForTheme(theme) {
    try {
        if (document.body && document.body.classList.contains('reels-active')) {
            theme = 'dark';
        }
        let isLight = true;
        if (theme === 'dark') {
            isLight = false;
        } else if (theme === 'light') {
            isLight = true;
        } else if (window.matchMedia) {
            isLight = !window.matchMedia('(prefers-color-scheme: dark)').matches;
        }

        const style = isLight ? 'LIGHT' : 'DARK';
        const themeStr = isLight ? 'light' : 'dark';

        // 1. Try AndroidBridge / vastoBridge JavascriptInterface (instantaneous call)
        const bridge = window.AndroidBridge || window.vastoBridge;
        if (bridge && typeof bridge.setNavigationBarTheme === 'function') {
            bridge.setNavigationBarTheme(themeStr);
            console.log('[NativeApp] Navigation bar theme updated via AndroidBridge to: ' + themeStr);
        } else if (bridge && typeof bridge.setSystemBarTheme === 'function') {
            bridge.setSystemBarTheme(themeStr);
            console.log('[NativeApp] System bar theme updated via AndroidBridge to: ' + themeStr);
        }

        // 2. Try Capacitor NavigationBar plugin (official plugin bridge)
        if (window.Capacitor && window.Capacitor.Plugins && window.Capacitor.Plugins.NavigationBar) {
            try {
                await window.Capacitor.Plugins.NavigationBar.setStyle({ style });
                console.log('[NativeApp] Navigation bar updated via Capacitor NavigationBar plugin to: ' + style);
            } catch (pluginErr) {
                console.warn('[NativeApp] Capacitor NavigationBar plugin error:', pluginErr);
            }
        }
    } catch (error) {
        console.error('[NativeApp] Failed to update navigation bar:', error);
    }
}

/**
 * Initialize caching for better performance
 */
function initCaching() {
    try {
        const theme = localStorage.getItem('theme');
        const fontScale = localStorage.getItem('font_scale');
        console.log('[NativeApp] Cached preferences loaded');
        
        if (window.vastoUsername) {
            sessionStorage.setItem('username', window.vastoUsername);
        }
    } catch (error) {
        console.error('[NativeApp] Failed to initialize caching:', error);
    }
}

/**
 * Native Camera & Filesystem Permissions
 */
async function requestNativeCameraPermissions() {
    if (!window.Capacitor || !window.Capacitor.Plugins || !window.Capacitor.Plugins.Camera) {
        return { camera: 'granted' };
    }
    try {
        const { Camera } = window.Capacitor.Plugins;
        let status = await Camera.checkPermissions();
        console.log('[NativeApp] Camera permissions check:', status);
        if (status.camera !== 'granted') {
            status = await Camera.requestPermissions({ permissions: ['camera'] });
            console.log('[NativeApp] Camera permissions requested:', status);
        }
        return status;
    } catch (err) {
        console.warn('[NativeApp] Error requesting camera permissions:', err);
        return { camera: 'denied' };
    }
}

async function requestNativeFilesystemPermissions() {
    if (!window.Capacitor || !window.Capacitor.Plugins || !window.Capacitor.Plugins.Filesystem) {
        return { publicStorage: 'granted' };
    }
    try {
        const { Filesystem } = window.Capacitor.Plugins;
        let status = await Filesystem.checkPermissions();
        console.log('[NativeApp] Filesystem permissions check:', status);
        if (status.publicStorage !== 'granted') {
            status = await Filesystem.requestPermissions();
            console.log('[NativeApp] Filesystem permissions requested:', status);
        }
        return status;
    } catch (err) {
        console.warn('[NativeApp] Error requesting filesystem permissions:', err);
        return { publicStorage: 'denied' };
    }
}

async function ensureNativeMediaPermissions() {
    const camPerm = await requestNativeCameraPermissions();
    const fsPerm = await requestNativeFilesystemPermissions();
    return { camera: camPerm, filesystem: fsPerm };
}

window.vastoPermissions = {
    requestCamera: requestNativeCameraPermissions,
    requestFilesystem: requestNativeFilesystemPermissions,
    ensureMedia: ensureNativeMediaPermissions
};

/**
 * Native Media Handling (Camera/Gallery)
 */
function initNativeMedia() {
    document.addEventListener('click', async (e) => {
        const target = e.target.closest('input[type="file"][capture]');
        if (target && window.Capacitor && window.Capacitor.Plugins && window.Capacitor.Plugins.Camera) {
            e.preventDefault();
            try {
                // Ensure permissions before capturing
                const perms = await requestNativeCameraPermissions();
                if (perms.camera === 'denied') {
                    console.warn('[NativeApp] Camera permission was denied');
                    return;
                }

                const { Camera } = window.Capacitor.Plugins;
                const image = await Camera.getPhoto({
                    quality: 90,
                    allowEditing: false,
                    resultType: 'uri',
                    source: 'CAMERA'
                });

                let blob;
                if (image.webPath) {
                    try {
                        const response = await fetch(image.webPath);
                        blob = await response.blob();
                    } catch (fetchErr) {
                        console.warn('[NativeApp] Failed to fetch webPath:', fetchErr);
                    }
                }
                if (!blob && image.dataUrl) {
                    const response = await fetch(image.dataUrl);
                    blob = await response.blob();
                }

                if (blob) {
                    const file = new File([blob], 'captured_image_' + Date.now() + '.' + (image.format || 'jpg'), { type: 'image/' + (image.format || 'jpeg') });
                    const dataTransfer = new DataTransfer();
                    dataTransfer.items.add(file);
                    target.files = dataTransfer.files;
                    target.dispatchEvent(new Event('change', { bubbles: true }));
                }
            } catch (error) {
                if (error && error.message !== 'User cancelled photos app') {
                    console.error('[NativeApp] Camera capture failed:', error);
                }
            }
        }
    }, true);
}

/**
 * Android Back Button Handling with Double-Tap to Exit
 */
let _lastBackPressTime = 0;

async function initBackNavigation() {
    try {
        if (!window.Capacitor || !window.Capacitor.Plugins || !window.Capacitor.Plugins.App) return;
        const { App } = window.Capacitor.Plugins;

        App.addListener('backButton', async () => {
            // 1. Dismiss active overlays/drawers first
            const dismissed = dismissActiveOverlays();
            if (dismissed) {
                if (window.Haptics) window.Haptics.impactLight();
                return;
            }

            const currentPath = window.location.pathname;
            const isRoot = currentPath === '/' || currentPath === '/home/' || currentPath === '';

            // 2. Non-root: pop browser history
            if (!isRoot && window.history.length > 1) {
                if (window.Haptics) window.Haptics.selection();
                window.history.back();
                return;
            }

            // 3. Root: double-tap to exit
            const now = Date.now();
            if (now - _lastBackPressTime < 2000) {
                if (window.Haptics) window.Haptics.impactMedium();
                await App.exitApp();
            } else {
                _lastBackPressTime = now;
                if (window.Haptics) window.Haptics.impactLight();

                const bridge = window.AndroidBridge || window.vastoBridge;
                if (bridge && typeof bridge.showToast === 'function') {
                    bridge.showToast('Press back again to exit');
                } else {
                    showInAppBackToast('Press back again to exit');
                }
            }
        });
    } catch (error) {
        console.error('[NativeApp] Failed to initialize back navigation:', error);
    }
}

async function initDeepLinkNavigation() {
    try {
        if (!window.Capacitor || !window.Capacitor.Plugins || !window.Capacitor.Plugins.App) return;
        const { App } = window.Capacitor.Plugins;

        App.addListener('appUrlOpen', (data) => {
            console.log('[NativeApp] Received appUrlOpen event:', data.url);
            if (!data || !data.url) return;
            try {
                let targetPath = null;
                if (data.url.startsWith('vasto://')) {
                    const withoutScheme = data.url.replace('vasto://', '');
                    const slashIndex = withoutScheme.indexOf('/');
                    targetPath = slashIndex !== -1 ? withoutScheme.substring(slashIndex) : '/' + withoutScheme;
                } else if (data.url.startsWith('http://') || data.url.startsWith('https://')) {
                    const parsed = new URL(data.url);
                    targetPath = parsed.pathname + parsed.search;
                }

                if (targetPath && targetPath !== (window.location.pathname + window.location.search)) {
                    if (window.htmx && document.getElementById('page-content-target')) {
                        window.htmx.ajax('GET', targetPath, { target: '#page-content-target', swap: 'innerHTML' });
                        window.history.pushState({}, '', targetPath);
                    } else {
                        window.location.href = targetPath;
                    }
                }
            } catch (err) {
                console.error('[NativeApp] Error handling deep link URL:', err);
            }
        });
    } catch (error) {
        console.error('[NativeApp] Failed to initialize deep link navigation:', error);
    }
}

function showInAppBackToast(message) {
    let toast = document.getElementById('vasto-back-toast');
    if (!toast) {
        toast = document.createElement('div');
        toast.id = 'vasto-back-toast';
        toast.style.cssText = 'position:fixed;bottom:calc(85px + var(--vasto-safe-area-bottom, 0px));left:50%;transform:translateX(-50%);background:rgba(15,23,42,0.92);color:#fff;font-size:13px;font-weight:600;padding:8px 18px;border-radius:24px;box-shadow:0 4px 16px rgba(0,0,0,0.3);z-index:100000;pointer-events:none;transition:opacity 0.25s ease;backdrop-filter:blur(8px);';
        document.body.appendChild(toast);
    }
    toast.textContent = message;
    toast.style.opacity = '1';
    clearTimeout(toast._fadeTimeout);
    toast._fadeTimeout = setTimeout(() => {
        toast.style.opacity = '0';
    }, 1800);
}

/**
 * Dismisses any active UI overlays
 */
function dismissActiveOverlays() {
    let dismissed = false;

    // Bootstrap Offcanvas (sidebars / navigation drawers)
    const activeOffcanvas = document.querySelectorAll('.offcanvas.show');
    activeOffcanvas.forEach(el => {
        if (window.bootstrap && window.bootstrap.Offcanvas) {
            const instance = window.bootstrap.Offcanvas.getInstance(el);
            if (instance) {
                instance.hide();
                dismissed = true;
            }
        }
        if (!dismissed) {
            el.classList.remove('show');
            dismissed = true;
        }
    });
    if (dismissed) return true;

    // Modals
    const activeModals = document.querySelectorAll('.modal.show, #vastoStatusModal.show');
    activeModals.forEach(modalEl => {
        if (window.bootstrap && window.bootstrap.Modal) {
            const modal = window.bootstrap.Modal.getInstance(modalEl);
            if (modal) {
                modal.hide();
                dismissed = true;
            }
        }
        if (!dismissed) {
            modalEl.classList.remove('show');
            modalEl.style.display = 'none';
            document.body.classList.remove('modal-open');
            const backdrop = document.querySelector('.modal-backdrop');
            if (backdrop) backdrop.remove();
            dismissed = true;
        }
    });
    if (dismissed) return true;

    // Custom Overlays & Menus
    const customOverlays = document.querySelectorAll('.overlay.show, .emoji-picker-modal.show, .attachment-modal.show, .voice-recording-preview.show, .context-menu.show, #themeModal.show, #voiceModal.show, #attachmentModal.show, .dropdown-menu.show');
    customOverlays.forEach(overlay => {
        overlay.classList.remove('show');
        if (overlay.classList.contains('context-menu') || overlay.classList.contains('dropdown-menu')) {
            overlay.style.display = 'none';
        }
        dismissed = true;
    });

    return dismissed;
}

/**
 * Virtual Keyboard (IME) Viewport Management
 * Tracks baseline viewport height per orientation so Android adjustResize and iOS visualViewport
 * both keep body.keyboard-open stable without double-jumping safe-area bottom padding.
 */
function initKeyboardManager() {
    if (window._vasto_keyboard_manager_initialized) return;
    window._vasto_keyboard_manager_initialized = true;

    const NON_TEXT_INPUT_TYPES = new Set([
        'checkbox', 'radio', 'button', 'submit', 'reset',
        'file', 'range', 'color', 'hidden', 'image'
    ]);

    function isTextEntryElement(el) {
        if (!el || typeof el !== 'object') return false;
        if (el.isContentEditable) return true;
        const tag = el.tagName;
        if (tag === 'TEXTAREA') return true;
        if (tag === 'INPUT') {
            const type = (el.getAttribute('type') || el.type || 'text').toLowerCase();
            return !NON_TEXT_INPUT_TYPES.has(type) && !el.readOnly && !el.disabled;
        }
        return false;
    }

    function getViewportHeight() {
        return window.visualViewport ? window.visualViewport.height : window.innerHeight;
    }

    let maxViewportHeight = Math.max(window.innerHeight || 0, getViewportHeight() || 0);
    let focusLockUntil = 0;

    function setKeyboardState(isOpen, keyboardHeightPx) {
        const root = document.documentElement;
        const body = document.body;
        const heightVal = Math.max(0, Math.round(keyboardHeightPx || 0));
        if (root) {
            root.style.setProperty('--vasto-keyboard-height', heightVal + 'px');
            root.classList.toggle('keyboard-open', isOpen);
        }
        if (body) {
            body.classList.toggle('keyboard-open', isOpen);
        }
    }

    function handleViewportChange() {
        const currentHeight = getViewportHeight();
        const layoutHeight = window.innerHeight || currentHeight;
        if (currentHeight > maxViewportHeight || layoutHeight > maxViewportHeight) {
            maxViewportHeight = Math.max(maxViewportHeight, currentHeight, layoutHeight);
        }

        const heightDrop = Math.max(0, maxViewportHeight - currentHeight);
        const nativeImeOpen = document.documentElement.dataset.imeVisible === 'true';
        const isKeyboardVisible = nativeImeOpen || heightDrop > 110;

        if (isKeyboardVisible) {
            setKeyboardState(true, heightDrop);
        } else if (performance.now() >= focusLockUntil) {
            setKeyboardState(false, 0);
        }
    }

    if (window.visualViewport) {
        window.visualViewport.addEventListener('resize', handleViewportChange, { passive: true });
        window.visualViewport.addEventListener('scroll', handleViewportChange, { passive: true });
    }
    window.addEventListener('resize', handleViewportChange, { passive: true });

    window.addEventListener('orientationchange', function() {
        setTimeout(function() {
            maxViewportHeight = Math.max(window.innerHeight || 0, getViewportHeight() || 0);
            handleViewportChange();
        }, 180);
    }, { passive: true });

    document.addEventListener('focusin', function(e) {
        if (isTextEntryElement(e.target)) {
            focusLockUntil = performance.now() + 380;
            setKeyboardState(true, Math.max(0, maxViewportHeight - getViewportHeight()));
        }
    }, { passive: true });

    document.addEventListener('focusout', function(e) {
        if (isTextEntryElement(e.target)) {
            focusLockUntil = 0;
            setTimeout(function() {
                if (!isTextEntryElement(document.activeElement)) {
                    handleViewportChange();
                }
            }, 80);
        }
    }, { passive: true });
}

/**
 * Native-style Pull-to-Refresh with tactile haptic feedback
 */
function initPullToRefresh() {
    let startY = 0;
    let currentY = 0;
    let isPulling = false;
    let hapticTriggered = false;
    // Raised from 65 → 80px so a casual short swipe cannot accidentally fire a reload.
    const threshold = 80;
    // Minimum raw finger travel (px) before the indicator even starts appearing.
    const MIN_SHOW_PX = 30;

    let ptrIndicator = document.getElementById('vasto-ptr-indicator');
    if (!ptrIndicator) {
        ptrIndicator = document.createElement('div');
        ptrIndicator.id = 'vasto-ptr-indicator';
        ptrIndicator.style.cssText = 'position:fixed;top:calc(var(--navbar-height, 56px) + var(--vasto-safe-area-top, 0px) + 8px);left:50%;transform:translate(-50%, -150%);width:36px;height:36px;border-radius:50%;background:var(--card-bg, #ffffff);box-shadow:0 3px 12px rgba(0,0,0,0.18);display:flex;align-items:center;justify-content:center;z-index:9998;pointer-events:none;transition:transform 0.15s cubic-bezier(0.2,0,0.2,1), opacity 0.2s ease;opacity:0;';
        ptrIndicator.innerHTML = '<i aria-hidden="true" data-lucide="rotate-cw" class="vasto-icon" style="font-size:18px;color:var(--primary, #2563eb);display:inline-block;transition:transform 0.2s;"></i>';
        document.body.appendChild(ptrIndicator);
        if (window.VastoIcons) VastoIcons.render(ptrIndicator);
    }

    const icon = ptrIndicator.querySelector('[data-lucide]');

    /**
     * Returns true if the touch target is inside a child element that can itself
     * scroll vertically (e.g. a chat message list, a modal body, a horizontal carousel).
     * We must NOT activate PTR in those cases.
     */
    function touchStartsInScrollableChild(target) {
        const bodyClass = document.body.classList;
        if (bodyClass.contains('in-conversation-active') ||
            bodyClass.contains('pwanimate-active') ||
            bodyClass.contains('modal-open')) {
            return true;
        }
        let el = target;
        while (el && el !== document.body && el !== document.documentElement) {
            if (el.scrollHeight > el.clientHeight + 1) {
                const overflowY = window.getComputedStyle(el).overflowY;
                if (overflowY === 'auto' || overflowY === 'scroll') return true;
            }
            el = el.parentElement;
        }
        return false;
    }

    document.addEventListener('touchstart', function(e) {
        // Always reset currentY to avoid stale diff from a previous drag.
        currentY = 0;
        startY = 0;

        if (window.scrollY <= 2 && e.touches.length === 1) {
            // Don't activate PTR when in fullscreen reels or inside a scrollable child container.
            if (document.body.classList.contains('reels-active') || touchStartsInScrollableChild(e.target)) {
                isPulling = false;
                return;
            }
            startY = e.touches[0].clientY;
            currentY = startY; // initialise to same point — diff starts at 0
            isPulling = true;
            hapticTriggered = false;
        } else {
            isPulling = false;
        }
    }, { passive: true });

    document.addEventListener('touchmove', function(e) {
        if (!isPulling || window.scrollY > 2) return;
        currentY = e.touches[0].clientY;
        const diff = currentY - startY;

        // Only start showing the indicator after MIN_SHOW_PX of deliberate downward drag.
        if (diff > MIN_SHOW_PX) {
            const pullDistance = Math.min(diff * 0.45, threshold + 25);
            ptrIndicator.style.opacity = String(Math.min(pullDistance / threshold, 1));
            ptrIndicator.style.transform = 'translate(-50%, ' + pullDistance + 'px)';
            if (icon) icon.style.transform = 'rotate(' + (pullDistance * 3) + 'deg)';

            if (pullDistance >= threshold && !hapticTriggered) {
                hapticTriggered = true;
                if (window.Haptics) window.Haptics.impactLight();
            } else if (pullDistance < threshold) {
                hapticTriggered = false;
            }
        }
    }, { passive: true });

    function resetPullIndicator() {
        isPulling = false;
        ptrIndicator.style.opacity = '0';
        ptrIndicator.style.transform = 'translate(-50%, -150%)';
    }

    document.addEventListener('touchend', function() {
        if (!isPulling) return;
        const diff = currentY - startY;
        isPulling = false;

        if (diff * 0.45 >= threshold) {
            if (window.Haptics) window.Haptics.selection();
            ptrIndicator.style.transform = 'translate(-50%, ' + threshold + 'px)';
            if (icon) {
                icon.style.animation = 'spin 0.8s linear infinite';
            }
            setTimeout(() => {
                window.location.reload();
            }, 300);
        } else {
            resetPullIndicator();
        }
    }, { passive: true });

    document.addEventListener('touchcancel', resetPullIndicator, { passive: true });
}

/**
 * Native App Update Notification & Version Management
 */
function injectNativeUpdateStyles() {
    if (document.getElementById('vasto-native-update-styles')) return;
    const style = document.createElement('style');
    style.id = 'vasto-native-update-styles';
    style.textContent = `
        #vasto-native-update-banner {
            position: fixed;
            right: 16px;
            left: 16px;
            max-width: 420px;
            margin: 0 auto;
            bottom: calc(84px + var(--vasto-safe-area-bottom, 0px));
            z-index: 10002;
            background: var(--card-bg, #ffffff);
            color: var(--text-dark, #0f172a);
            border: 1px solid var(--border, #e2e8f0);
            border-radius: 16px;
            box-shadow: 0 10px 30px rgba(0, 0, 0, 0.18);
            overflow: hidden;
            animation: vasto-banner-fade-up 0.3s cubic-bezier(0.16, 1, 0.3, 1);
        }
        [data-theme="dark"] #vasto-native-update-banner {
            background: var(--card-bg, #1e293b);
            color: var(--text-primary, #f8fafc);
            border-color: var(--border, #334155);
        }
        .vasto-native-update-inner {
            display: flex;
            align-items: center;
            gap: 12px;
            padding: 12px 16px;
        }
        .vasto-native-update-icon {
            flex-shrink: 0;
            display: flex;
            align-items: center;
        }
        .vasto-native-update-content {
            flex: 1;
            min-width: 0;
        }
        .vasto-native-update-title {
            font-weight: 700;
            font-size: 14px;
            display: flex;
            align-items: center;
            gap: 6px;
            line-height: 1.2;
            color: var(--text-dark, #0f172a);
        }
        [data-theme="dark"] .vasto-native-update-title {
            color: var(--text-primary, #f8fafc);
        }
        .vasto-native-update-badge {
            background: var(--primary-light, #dbeafe);
            color: var(--primary, #2563eb);
            font-size: 10px;
            font-weight: 700;
            padding: 2px 6px;
            border-radius: 6px;
            letter-spacing: 0.5px;
        }
        [data-theme="dark"] .vasto-native-update-badge {
            background: #312e81;
            color: #a5b4fc;
        }
        .vasto-native-update-sub {
            font-size: 12px;
            color: var(--text-secondary, #64748b);
            margin-top: 3px;
            line-height: 1.3;
        }
        .vasto-native-update-actions {
            display: flex;
            flex-direction: column;
            gap: 6px;
            flex-shrink: 0;
        }
        .vasto-native-later-btn {
            background: transparent;
            border: none;
            padding: 0;
            font-size: 11px;
            color: var(--text-secondary, #64748b);
            cursor: pointer;
            text-align: center;
            text-decoration: underline;
            text-underline-offset: 2px;
        }
        .vasto-native-later-btn:hover {
            color: var(--text-primary, #0f172a);
        }
        [data-theme="dark"] .vasto-native-later-btn:hover {
            color: #ffffff;
        }
        #vasto-mandatory-modal-backdrop {
            position: fixed;
            top: 0;
            left: 0;
            right: 0;
            bottom: 0;
            background: rgba(0, 0, 0, 0.85);
            backdrop-filter: blur(8px);
            -webkit-backdrop-filter: blur(8px);
            z-index: 100000;
            display: flex;
            align-items: center;
            justify-content: center;
            padding: 20px;
        }
        .vasto-mandatory-modal {
            background: var(--card-bg, #ffffff);
            border-radius: 20px;
            padding: 28px 24px;
            max-width: 400px;
            width: 100%;
            text-align: center;
            box-shadow: 0 20px 40px rgba(0, 0, 0, 0.4);
            border: 1px solid var(--border, #e2e8f0);
        }
        [data-theme="dark"] .vasto-mandatory-modal {
            background: var(--card-bg, #1e293b);
            color: var(--text-primary, #f8fafc);
            border-color: var(--border, #334155);
        }
    `;
    document.head.appendChild(style);
}

async function getInstalledAppVersion() {
    // 1. Try AndroidBridge / vastoBridge getAppVersionInfo
    const bridge = window.AndroidBridge || window.vastoBridge;
    if (bridge && typeof bridge.getAppVersionInfo === 'function') {
        try {
            const info = JSON.parse(bridge.getAppVersionInfo());
            if (info && (info.versionName || info.versionCode)) {
                return {
                    version: String(info.versionName || '1.0.0').replace(/^v/, '').trim(),
                    build: parseInt(info.versionCode || '1', 10)
                };
            }
        } catch (e) {
            console.warn('[NativeApp] getAppVersionInfo parse error:', e);
        }
    }

    // 2. Try Capacitor App plugin via registerPlugin, Plugins.App, or nativePromise
    if (window.Capacitor) {
        try {
            const App = (window.Capacitor.Plugins && window.Capacitor.Plugins.App) ||
                      (typeof window.Capacitor.registerPlugin === 'function' && window.Capacitor.registerPlugin('App'));
            if (App && typeof App.getInfo === 'function') {
                const appInfo = await App.getInfo();
                if (appInfo && (appInfo.version || appInfo.build)) {
                    return {
                        version: String(appInfo.version || '1.0.0').replace(/^v/, '').trim(),
                        build: parseInt(appInfo.build || '1', 10)
                    };
                }
            } else if (typeof window.Capacitor.nativePromise === 'function') {
                const rawInfo = await window.Capacitor.nativePromise('App', 'getInfo');
                if (rawInfo && (rawInfo.version || rawInfo.build)) {
                    return {
                        version: String(rawInfo.version || '1.0.0').replace(/^v/, '').trim(),
                        build: parseInt(rawInfo.build || '1', 10)
                    };
                }
            }
        } catch (e) {
            console.warn('[NativeApp] Capacitor App.getInfo error:', e);
        }
    }

    // 3. Try User-Agent parsing
    if (typeof navigator !== 'undefined' && navigator.userAgent) {
        const uaMatch = navigator.userAgent.match(/vastoApp\/Android\/([0-9\.]+)/);
        if (uaMatch && uaMatch[1]) {
            const uaBuildMatch = navigator.userAgent.match(/Build\/([0-9]+)/);
            return {
                version: uaMatch[1].trim(),
                build: uaBuildMatch ? parseInt(uaBuildMatch[1], 10) : 1
            };
        }
    }

    const cachedVer = localStorage.getItem('vasto_installed_apk_version') || '1.0.0';
    const cachedBuild = parseInt(localStorage.getItem('vasto_installed_apk_build') || '1', 10);
    return { version: cachedVer.replace(/^v/, '').trim(), build: cachedBuild };
}

function triggerNativeApkDownload(apkUrl) {
    let url = apkUrl || '/download/app/latest/';
    if (!url.startsWith('http')) {
        url = window.location.origin + (url.startsWith('/') ? '' : '/') + url;
    }
    const bridge = window.AndroidBridge || window.vastoBridge;
    if (bridge && typeof bridge.openExternalUrl === 'function') {
        bridge.openExternalUrl(url);
    } else {
        window.open(url, '_blank');
    }
}

/**
 * In-place APK update (Capacitor only): downloads via the native
 * AppUpdater plugin and fires the system installer. Same signing key +
 * higher versionCode installs OVER the app — login and data preserved,
 * no uninstall. Returns a promise resolving true when the native path
 * handled it, false when the caller should fall back (downloads page).
 */
function vastoInPlaceUpdate(apkUrl) {
    var plugins = (window.Capacitor && window.Capacitor.Plugins) || {};
    if (!plugins.AppUpdater || typeof plugins.AppUpdater.downloadAndInstall !== 'function') {
        return Promise.resolve(false);
    }
    var url = apkUrl || '/download/app/latest/';
    if (!url.startsWith('http')) {
        url = window.location.origin + (url.startsWith('/') ? '' : '/') + url;
    }
    return plugins.AppUpdater.downloadAndInstall({ url: url }).then(function(res) {
        return res && res.status === 'install_started';
    }).catch(function(err) {
        console.warn('[vasto-NATIVE] In-place update failed, falling back:', err && err.message);
        return false;
    });
}
window.vastoInPlaceUpdate = vastoInPlaceUpdate;

function openNativeUpdateDownloadPage() {
    // Keep update navigation inside the app and let the downloads page manage the APK state.
    window.location.href = '/downloads/?native_update=1#downloads-actions';
}

function semverCompare(v1, v2) {
    if (!v1 || !v2) return 0;
    const p1 = v1.replace(/^v/, '').split('.').map(Number);
    const p2 = v2.replace(/^v/, '').split('.').map(Number);
    for (let i = 0; i < Math.max(p1.length, p2.length); i++) {
        const num1 = p1[i] || 0;
        const num2 = p2[i] || 0;
        if (num1 > num2) return 1;
        if (num1 < num2) return -1;
    }
    return 0;
}
window.semverCompare = semverCompare;

function isRunningInNativeApp() {
    return Boolean(
        (window.AndroidBridge && typeof window.AndroidBridge.getAppVersionInfo === 'function') ||
        (window.vastoBridge && typeof window.vastoBridge.getAppVersionInfo === 'function') ||
        (window.Capacitor && typeof window.Capacitor.isNativePlatform === 'function' && window.Capacitor.isNativePlatform()) ||
        (typeof navigator !== 'undefined' && /vastoApp\/Android/i.test(navigator.userAgent))
    );
}
window.isRunningInNativeApp = isRunningInNativeApp;

async function checkNativeAppUpdates(manual) {
    try {
        // Strict separation: Only run native update checks when inside the native app
        if (!isRunningInNativeApp()) {
            // Clean up legacy cookie on web/PWA so it never pollutes server context
            document.cookie = 'vasto_native_version=; path=/; max-age=0; SameSite=Lax';
            return;
        }

        const installed = await getInstalledAppVersion();
        if (installed && installed.version) {
            localStorage.setItem('vasto_installed_apk_version', installed.version);
            localStorage.setItem('vasto_installed_apk_build', String(installed.build));
            document.cookie = 'vasto_native_version=' + encodeURIComponent(installed.version) + '; path=/; max-age=31536000; SameSite=Lax';
        }

        const res = await fetch('/api/releases/version_check/?installed_build=' + installed.build + '&installed_version=' + encodeURIComponent(installed.version));
        const data = res.ok ? await res.json() : {
            update_available: false,
            latest_version: installed.version,
            latest_apk_version: installed.version,
            running_version: installed.version
        };

        // Real-time GitHub Releases API check fallback
        try {
            const ghRes = await fetch('https://api.github.com/repos/2006-zayne/pwaninet/releases/latest');
            if (ghRes.ok) {
                const ghData = await ghRes.json();
                const ghTag = (ghData.tag_name || '').replace(/^v/, '').trim();
                const hasApk = ghData.assets && ghData.assets.some(function(a) {
                    return (a.name || '').endsWith('.apk');
                });

                if (ghTag) {
                    if (!data.latest_version || semverCompare(ghTag, data.latest_version) > 0) {
                        data.latest_version = ghTag;
                    }
                    if (hasApk) {
                        if (!data.latest_apk_version || semverCompare(ghTag, data.latest_apk_version) > 0) {
                            data.latest_apk_version = ghTag;
                        }
                    }
                }
            }
        } catch (ghErr) {
            // Ignore offline or rate limits
        }

        // Ensure latest numbers are never lower than what client actually has installed
        if (semverCompare(installed.version, data.latest_apk_version) > 0) {
            data.latest_apk_version = installed.version;
        }
        if (semverCompare(installed.version, data.latest_version) > 0) {
            data.latest_version = installed.version;
        }

        const targetApkVer = data.latest_apk_version || data.latest_version;

        // Strict invariant: update is ONLY available if targetApkVer is strictly higher than installed.version
        if (semverCompare(targetApkVer, installed.version) > 0) {
            data.update_available = true;
            data.running_version = installed.version; // STICKS!
        } else {
            data.update_available = false;
            // Running version is the installed version or latest web version if higher
            data.running_version = semverCompare(installed.version, data.latest_version) >= 0 ? installed.version : data.latest_version;
            const existingBanner = document.getElementById('vasto-native-update-banner');
            if (existingBanner) existingBanner.remove();
            const existingModal = document.getElementById('vasto-mandatory-modal-backdrop');
            if (existingModal) existingModal.remove();
        }

        // Hydrate running version in DOM (footer, about page, updates page)
        const effectiveVer = data.running_version || installed.version;
        const curVerElements = document.querySelectorAll('.app-current-version, #current-version');
        curVerElements.forEach(function(el) {
            if (el.id === 'footer-app-version') {
                el.textContent = 'Version ' + effectiveVer;
            } else {
                el.textContent = effectiveVer;
            }
        });

        // Check if Settings page native update card is present in DOM
        const card = document.getElementById('settings-native-update-card');
        if (card) {
            const installedVerSpan = document.getElementById('native-installed-version');
            if (installedVerSpan) installedVerSpan.textContent = 'v' + installed.version;

            const latestVerSpan = document.getElementById('native-latest-version-meta');
            if (latestVerSpan) latestVerSpan.textContent = 'Latest v' + targetApkVer;

            const badge = document.getElementById('native-app-status-badge');
            const desc = document.getElementById('native-app-update-desc');
            const updateBtn = document.getElementById('native-app-download-update-btn');
            const checkBtn = document.getElementById('native-app-check-update-btn');

            if (data.update_available) {
                if (badge) {
                    badge.textContent = 'Update Available';
                    badge.style.background = '#fef3c7';
                    badge.style.color = '#d97706';
                }
                if (desc) {
                    desc.textContent = 'Version ' + targetApkVer + ' is available with native enhancements. Please install the new APK build.';
                }
                if (updateBtn) {
                    updateBtn.classList.remove('d-none');
                    updateBtn.classList.add('d-inline-flex');
                    updateBtn.removeAttribute('href');
                    updateBtn.onclick = function(e) {
                        e.preventDefault();
                        vastoInPlaceUpdate('/download/app/latest/').then(function(handled) {
                            if (!handled) {
                                window.location.href = '/downloads/?native_update=1#downloads-actions';
                            }
                        });
                    };
                }
                if (checkBtn) {
                    checkBtn.classList.add('btn-outline-secondary');
                    checkBtn.classList.remove('btn-outline-primary');
                }
            } else {
                if (badge) {
                    badge.textContent = 'Up to date';
                    badge.style.background = '#dcfce7';
                    badge.style.color = '#15803d';
                }
                if (desc) {
                    desc.textContent = 'You have the latest version of the native Android app installed (v' + installed.version + ').';
                }
                if (updateBtn) {
                    updateBtn.classList.add('d-none');
                    updateBtn.classList.remove('d-inline-flex');
                }
                if (checkBtn) {
                    checkBtn.classList.remove('btn-outline-secondary');
                    checkBtn.classList.add('btn-outline-primary');
                }
            }
        }

        if (manual && !data.update_available) {
            alert('vasto is up to date! You are running version ' + effectiveVer + '.');
            return;
        }

        if (data.update_available && semverCompare(targetApkVer, installed.version) > 0) {
            if (manual) {
                showNativeUpdateBanner(data);
                if (confirm('A new native version (v' + targetApkVer + ') is available! Would you like to download the APK update now?')) {
                    vastoInPlaceUpdate('/download/app/latest/').then(function(handled) {
                        if (!handled) {
                            openNativeUpdateDownloadPage();
                        }
                    });
                }
                return;
            }

            // Check for mandatory update
            if (data.mandatory_update) {
                showMandatoryUpdateModal(data);
                return;
            }

            // Check snooze for standard optional prompt
            const snoozedUntil = parseInt(localStorage.getItem('vasto_native_update_snooze') || '0', 10);
            if (!manual && snoozedUntil && Date.now() < snoozedUntil) {
                return;
            }

            showNativeUpdateBanner(data);
        }
    } catch (e) {
        console.warn('[NativeApp] Update check failed:', e);
        if (manual) {
            alert('Unable to check for updates. Please verify your internet connection.');
        }
    }
}

function showNativeUpdateBanner(data) {
    if (document.getElementById('vasto-native-update-banner')) return;
    injectNativeUpdateStyles();

    const targetVer = data.latest_apk_version || data.latest_version;
    const banner = document.createElement('div');
    banner.id = 'vasto-native-update-banner';
    banner.innerHTML = `
        <div class="vasto-native-update-inner">
            <div class="vasto-native-update-icon">
                <img src="/static/images/vasto-app-icon.png" alt="vasto" width="42" height="42" style="border-radius:10px;"/>
            </div>
            <div class="vasto-native-update-content">
                <div class="vasto-native-update-title">
                    <span>vasto Update</span>
                    <span class="vasto-native-update-badge">v${targetVer}</span>
                </div>
                <div class="vasto-native-update-sub">
                    ${data.release_title || 'New update available with performance enhancements.'}
                </div>
            </div>
            <div class="vasto-native-update-actions">
                <button type="button" class="btn btn-primary btn-sm" id="vasto-native-update-download-btn">
                    <i aria-hidden="true" data-lucide="download" class="vasto-icon me-1"></i>Update
                </button>
                <button type="button" class="vasto-native-later-btn" id="vasto-native-update-later-btn">
                    Later
                </button>
            </div>
        </div>
    `;
    document.body.appendChild(banner);

    const dlBtn = document.getElementById('vasto-native-update-download-btn');
    if (dlBtn) {
        dlBtn.addEventListener('click', function() {
            dlBtn.disabled = true;
            vastoInPlaceUpdate('/download/app/latest/').then(function(handled) {
                if (!handled) {
                    openNativeUpdateDownloadPage();
                }
                banner.remove();
            });
        });
    }

    const laterBtn = document.getElementById('vasto-native-update-later-btn');
    if (laterBtn) {
        laterBtn.addEventListener('click', function() {
            banner.remove();
            // Snooze for 24 hours
            localStorage.setItem('vasto_native_update_snooze', String(Date.now() + 86400000));
        });
    }
}

function showMandatoryUpdateModal(data) {
    if (document.getElementById('vasto-mandatory-modal-backdrop')) return;
    injectNativeUpdateStyles();

    const targetVer = data.latest_apk_version || data.latest_version;
    const backdrop = document.createElement('div');
    backdrop.id = 'vasto-mandatory-modal-backdrop';
    backdrop.innerHTML = `
        <div class="vasto-mandatory-modal">
            <img src="/static/images/vasto-app-icon.png" alt="vasto" width="56" height="56" style="border-radius:14px; margin-bottom: 16px;"/>
            <h4 style="font-weight: 700; margin-bottom: 8px;">Update Required</h4>
            <p style="font-size: 14px; color: var(--text-secondary, #64748b); margin-bottom: 20px;">
                A critical update (v${targetVer}) is required to continue using vasto. Please download and install the latest APK.
            </p>
            <button type="button" class="btn btn-primary w-100 py-2" id="vasto-mandatory-download-btn" style="font-weight: 600;">
                <i aria-hidden="true" data-lucide="download" class="vasto-icon me-2"></i>Download & Install Update
            </button>
        </div>
    `;
    document.body.appendChild(backdrop);

    const btn = document.getElementById('vasto-mandatory-download-btn');
    if (btn) {
        btn.addEventListener('click', function() {
            btn.disabled = true;
            vastoInPlaceUpdate('/download/app/latest/').then(function(handled) {
                if (!handled) {
                    openNativeUpdateDownloadPage();
                } else {
                    btn.disabled = false;
                }
            });
        });
    }
}

function initNativeAppUpdates() {
    // Expose globally
    window.checkNativeAppUpdates = checkNativeAppUpdates;
    window.triggerNativeApkDownload = triggerNativeApkDownload;
    window.getInstalledAppVersion = getInstalledAppVersion;

    // Delay initial check slightly after app boot
    setTimeout(function() {
        checkNativeAppUpdates(false);
    }, 2000);

    // Re-check when app returns from background
    if (window.Capacitor && window.Capacitor.Plugins && window.Capacitor.Plugins.App) {
        window.Capacitor.Plugins.App.addListener('appStateChange', function(state) {
            if (state && state.isActive) {
                checkNativeAppUpdates(false);
            }
        });
    }

    // Re-evaluate Settings card on HTMX page swaps
    document.addEventListener('htmx:afterSwap', function() {
        if (document.getElementById('settings-native-update-card')) {
            checkNativeAppUpdates(false);
        }
    });
}

function getNativeCsrfToken() {
    const metaTag = document.querySelector('meta[name="csrf-token"]');
    if (metaTag && metaTag.getAttribute('content')) {
        return metaTag.getAttribute('content');
    }
    const hxHeaders = document.body && document.body.getAttribute('hx-headers');
    if (hxHeaders) {
        try {
            const parsed = JSON.parse(hxHeaders);
            if (parsed['X-CSRFToken']) return parsed['X-CSRFToken'];
        } catch (_) {}
    }
    const inputTag = document.querySelector('[name="csrfmiddlewaretoken"]');
    if (inputTag && inputTag.value) {
        return inputTag.value;
    }
    const cookies = document.cookie.split(';');
    for (let i = 0; i < cookies.length; i++) {
        const cookie = cookies[i].trim();
        if (cookie.startsWith('csrftoken=')) {
            return decodeURIComponent(cookie.substring('csrftoken='.length));
        }
    }
    return '';
}

/**
 * Initialize native push notifications (Capacitor FCM / APNS)
 */
async function initNativePush(requestIfPrompt = false) {
    if (!window.Capacitor || (typeof window.Capacitor.isNativePlatform === 'function' && !window.Capacitor.isNativePlatform())) {
        return;
    }

    const PushNotifications = window.Capacitor.Plugins && window.Capacitor.Plugins.PushNotifications;
    if (!PushNotifications) {
        console.warn('[vasto-NATIVE] PushNotifications plugin not available on window.Capacitor.Plugins');
        return;
    }

    try {
        let permStatus = await PushNotifications.checkPermissions();
        console.log('[vasto-NATIVE] Push permission status:', permStatus);

        if (permStatus.receive === 'prompt' || permStatus.receive === 'prompt-with-rationale') {
            if (requestIfPrompt) {
                permStatus = await PushNotifications.requestPermissions();
            } else {
                console.log('[vasto-NATIVE] Push permission is prompt state; deferring OS dialog to soft prompt');
                return;
            }
        }

        if (permStatus.receive !== 'granted') {
            console.warn('[vasto-NATIVE] Push notification permission not granted:', permStatus.receive);
            return;
        }

        // Register Android Notification Channels (Android 8.0+)
        // Unified channel 'vasto_notifications' + fallback channels
        if (typeof PushNotifications.createChannel === 'function') {
            try {
                await PushNotifications.createChannel({
                    id: 'vasto_notifications',
                    name: 'vasto Notifications',
                    description: 'All social updates, mentions, posts, documents, and messages',
                    importance: 5,
                    visibility: 1,
                    vibration: true,
                    lights: true,
                    lightColor: '#2563eb',
                    sound: 'default'
                });

                await PushNotifications.createChannel({
                    id: 'vasto_social',
                    name: 'Social Updates',
                    description: 'Likes, comments, shares, follows, and mentions',
                    importance: 5,
                    visibility: 1,
                    vibration: true,
                    sound: 'default'
                }).catch(() => {});

                await PushNotifications.createChannel({
                    id: 'vasto_messages',
                    name: 'Direct & Group Messages',
                    description: 'Chat messages and conversation updates',
                    importance: 5,
                    visibility: 1,
                    vibration: true,
                    sound: 'default'
                }).catch(() => {});

                console.log('[vasto-NATIVE] Push notification channels configured successfully');
            } catch (chanErr) {
                console.warn('[vasto-NATIVE] Failed to configure notification channels:', chanErr);
            }
        }

        // Guard: On Android, Firebase FCM crashes fatally if google-services.json is missing.
        // We strictly require explicit positive confirmation from native bridge before registering.
        const platformName = (window.Capacitor.getPlatform && window.Capacitor.getPlatform()) || '';
        const isAndroid = platformName === 'android' || navigator.userAgent.includes('Android');

        if (isAndroid) {
            let bridge = window.AndroidBridge || window.vastoBridge;
            if (!bridge || typeof bridge.isPushNotificationsAvailable !== 'function') {
                // Wait up to 1000ms for WebView bridge injection
                for (let i = 0; i < 20; i++) {
                    await new Promise(r => setTimeout(r, 50));
                    bridge = window.AndroidBridge || window.vastoBridge;
                    if (bridge && typeof bridge.isPushNotificationsAvailable === 'function') break;
                }
            }
            const isPushReady = bridge && typeof bridge.isPushNotificationsAvailable === 'function' && bridge.isPushNotificationsAvailable();
            if (!isPushReady) {
                console.warn('[vasto-NATIVE] Native push / Firebase is not initialized on this Android build (google-services.json missing). Push registration skipped to protect app stability.');
                return;
            }
        }

        // Helper to submit FCM token to backend
        async function submitFCMToken(tokenValue) {
            if (!tokenValue) return false;
            try {
                const response = await fetch('/api/push/subscribe/', {
                    method: 'POST',
                    credentials: 'same-origin',
                    headers: {
                        'Content-Type': 'application/json',
                        'X-CSRFToken': getNativeCsrfToken()
                    },
                    body: JSON.stringify({
                        token_type: 'FCM',
                        platform: isAndroid ? 'ANDROID_NATIVE' : 'IOS_NATIVE',
                        fcm_token: tokenValue,
                        user_agent: navigator.userAgent
                    })
                });

                if (response.ok) {
                    console.log('[vasto-NATIVE] Successfully registered native push token with backend');
                    localStorage.setItem('vasto_push_subscribed', 'true');
                    localStorage.setItem('vasto_fcm_token', tokenValue);
                    localStorage.removeItem('vasto_pending_fcm_token');
                    return true;
                } else {
                    console.warn('[vasto-NATIVE] Failed to register native push token with backend:', response.status);
                    localStorage.setItem('vasto_pending_fcm_token', tokenValue);
                    return false;
                }
            } catch (err) {
                console.error('[vasto-NATIVE] Error registering native push token:', err);
                localStorage.setItem('vasto_pending_fcm_token', tokenValue);
                return false;
            }
        }

        // Check if there is a pending token from a previous run before login
        const pendingToken = localStorage.getItem('vasto_pending_fcm_token');
        if (pendingToken) {
            submitFCMToken(pendingToken);
        }

        // Listen for successful registration
        PushNotifications.addListener('registration', async function(token) {
            console.log('[vasto-NATIVE] Push registration success, token:', token.value);
            if (!token || !token.value) return;
            await submitFCMToken(token.value);
        });

        // Listen for registration errors
        PushNotifications.addListener('registrationError', function(error) {
            console.error('[vasto-NATIVE] Push registration error:', error);
        });

        // Listen for foreground push notifications
        PushNotifications.addListener('pushNotificationReceived', function(notification) {
            console.log('[vasto-NATIVE] Foreground push received:', notification);
            showNativePushBanner(notification);
        });

        // Listen for user interaction on notification
        PushNotifications.addListener('pushNotificationActionPerformed', function(notification) {
            console.log('[vasto-NATIVE] Push action performed:', notification);
            const data = notification.notification && notification.notification.data;
            const targetUrl = data && (data.url || data.link || data.destination_url || data.click_action);
            if (targetUrl) {
                window.location.href = targetUrl;
            }
        });

        // Register with native push service (APNS on iOS / FCM on Android)
        try {
            await PushNotifications.register();
        } catch (regErr) {
            console.warn('[vasto-NATIVE] Push registration call failed gracefully:', regErr);
            return;
        }

    } catch (e) {
        console.error('[vasto-NATIVE] Failed to initialize native push notifications:', e);
    }
}

/**
 * Display an in-app foreground notification banner matching the vasto in-app notification card design.
 * Renders actor avatar, title, body, and post/document thumbnail previews. Also broadcasts on-screen toast.
 */
function showNativePushBanner(notification) {
    if (!notification) return;

    const data = notification.data || {};
    const convId = data.conversation_id ? String(data.conversation_id) : '';
    if (convId) {
        const activeChatEl = document.getElementById('chatMainArea');
        const activeConvId = activeChatEl && activeChatEl.dataset ? String(activeChatEl.dataset.conversationId || '') : '';
        const onThisChatUrl = window.location.pathname.indexOf('/messaging/conversation/' + convId) === 0;
        if (activeConvId === convId || onThisChatUrl) {
            return;
        }
    }

    // Trigger native haptic feedback
    try {
        if (window.AndroidBridge && typeof window.AndroidBridge.hapticNotification === 'function') {
            window.AndroidBridge.hapticNotification('SUCCESS');
        } else if (window.Haptics && typeof window.Haptics.impactLight === 'function') {
            window.Haptics.impactLight();
        }
    } catch (_) {}

    const title = notification.title || data.title || 'vasto';
    const body = notification.body || data.body || '';

    // Broadcast native on-screen toast via AndroidBridge
    try {
        const toastMessage = title ? `${title}: ${body}` : body;
        if (window.AndroidBridge && typeof window.AndroidBridge.showToast === 'function') {
            window.AndroidBridge.showToast(toastMessage);
        } else if (window.vastoBridge && typeof window.vastoBridge.showToast === 'function') {
            window.vastoBridge.showToast(toastMessage);
        }
    } catch (_) {}

    let icon = data.avatar_url;
    if (!icon && data.icon && (data.icon.startsWith('http://') || data.icon.startsWith('https://') || data.icon.startsWith('/'))) {
        icon = data.icon;
    }
    if (!icon && notification.icon && (notification.icon.startsWith('http://') || notification.icon.startsWith('https://') || notification.icon.startsWith('/'))) {
        icon = notification.icon;
    }
    if (!icon) {
        icon = '/static/images/web-app-manifest-192x192-rounded.png';
    }
    const previewImage = data.image || notification.image || data.thumbnail_url || null;
    const resourceType = (data.resource_type || '').toUpperCase();
    const resourceTitle = data.resource_title || '';
    const targetUrl = data.url || data.link || data.destination_url || '/notifications/';

    // Remove existing banner if any
    const existing = document.getElementById('vasto-foreground-push-banner');
    if (existing) {
        existing.remove();
    }

    const banner = document.createElement('div');
    banner.id = 'vasto-foreground-push-banner';
    banner.className = 'notif-item vasto-native-card-banner';
    banner.style.cssText = [
        'position: fixed',
        'top: calc(var(--vasto-safe-area-top, 0px) + 10px)',
        'left: 12px',
        'right: 12px',
        'max-width: 500px',
        'margin: 0 auto',
        'background: var(--bg-card, #ffffff)',
        'color: var(--text-primary, #1e293b)',
        'border: 1px solid var(--border-color, rgba(0, 0, 0, 0.12))',
        'border-radius: 16px',
        'box-shadow: 0 12px 30px -6px rgba(0, 0, 0, 0.2), 0 6px 12px -4px rgba(0, 0, 0, 0.1)',
        'padding: 12px 14px',
        'display: flex',
        'align-items: center',
        'gap: 12px',
        'z-index: 100000',
        'cursor: pointer',
        'transform: translateY(-130%)',
        'opacity: 0',
        'transition: transform 0.38s cubic-bezier(0.16, 1, 0.3, 1), opacity 0.3s ease',
        'user-select: none',
        '-webkit-user-select: none'
    ].join('; ');

    // Build right-side preview column matching in-app notification card
    let previewHtml = '';
    if (previewImage) {
        previewHtml = `
            <div class="notif-preview-col flex-shrink-0" style="width: 48px; height: 48px; border-radius: 10px; overflow: hidden; border: 1px solid var(--border, rgba(0,0,0,0.1)); background-color: var(--bg-secondary, #f8fafc); display: flex; align-items: center; justify-content: center;">
                <img src="${previewImage}" alt="Preview" style="width: 100%; height: 100%; object-fit: cover;" onerror="this.parentElement.style.display='none';">
            </div>
        `;
    } else if (resourceType === 'DOCUMENT' || (data.notification_type && data.notification_type.includes('DOC'))) {
        previewHtml = `
            <div class="notif-preview-col flex-shrink-0" style="width: 48px; height: 48px; border-radius: 10px; display: flex; align-items: center; justify-content: center; background-color: var(--bg-secondary, #f1f5f9); border: 1px solid var(--border, rgba(0,0,0,0.1));">
                <i aria-hidden="true" data-lucide="file-text" class="vasto-icon" style="font-size: 1.35rem; color: var(--text-secondary, #64748b);"></i>
            </div>
        `;
    } else if (resourceType === 'POST' || (data.notification_type && (data.notification_type.includes('POST') || data.notification_type === 'LIKE' || data.notification_type === 'COMMENT'))) {
        previewHtml = `
            <div class="notif-preview-col flex-shrink-0" style="width: 48px; height: 48px; border-radius: 10px; display: flex; align-items: center; justify-content: center; background-color: var(--bg-secondary, #f1f5f9); border: 1px solid var(--border, rgba(0,0,0,0.1));">
                <i aria-hidden="true" data-lucide="message-square" class="vasto-icon" style="font-size: 1.35rem; color: var(--text-secondary, #64748b);"></i>
            </div>
        `;
    }

    banner.innerHTML = `
        <div class="notif-avatar-col flex-shrink-0" style="position: relative;">
            <img src="${icon}" alt="Avatar" style="width: 44px; height: 44px; border-radius: 50%; object-fit: cover; border: 1.5px solid var(--border, rgba(0,0,0,0.1)); background-color: var(--bg-secondary, #f1f5f9);" onerror="this.src='/static/images/web-app-manifest-192x192-rounded.png';">
        </div>
        <div class="notif-body flex-grow-1" style="min-width: 0;">
            <div class="notif-title" style="font-size: 0.88rem; font-weight: 700; color: var(--text-primary, #0f172a); line-height: 1.25; margin-bottom: 2px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;">
                ${title}
            </div>
            <div class="notif-message" style="font-size: 0.82rem; color: var(--text-secondary, #475569); line-height: 1.35; overflow: hidden; text-overflow: ellipsis; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical;">
                ${body}
            </div>
            ${resourceTitle && resourceTitle !== body ? `<div style="font-size: 0.75rem; color: var(--text-muted, #94a3b8); margin-top: 2px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;">“${resourceTitle}”</div>` : ''}
        </div>
        ${previewHtml}
        <button type="button" aria-label="Dismiss" style="background: none; border: none; padding: 4px 6px; cursor: pointer; color: var(--text-secondary, #94a3b8); font-size: 1.35rem; line-height: 1; display: flex; align-items: center; justify-content: center; flex-shrink: 0; margin-left: 2px;">
            &times;
        </button>
    `;

    // Click handler to open target
    banner.addEventListener('click', function(e) {
        if (e.target.closest('button')) {
            dismissBanner();
            return;
        }
        dismissBanner();
        if (targetUrl) {
            window.location.href = targetUrl;
        }
    });

    document.body.appendChild(banner);

    // Animate in
    requestAnimationFrame(() => {
        banner.style.transform = 'translateY(0)';
        banner.style.opacity = '1';
    });

    let dismissTimer = setTimeout(dismissBanner, 6000);

    function dismissBanner() {
        clearTimeout(dismissTimer);
        banner.style.transform = 'translateY(-130%)';
        banner.style.opacity = '0';
        setTimeout(() => {
            if (banner.parentNode) {
                banner.parentNode.removeChild(banner);
            }
        }, 380);
    }
}

// Expose globally
window.initNativePush = initNativePush;
window.showNativePushBanner = showNativePushBanner;


// Initialize when DOM is ready
if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', function() {
        const domReadyTime = performance.now();
        console.log('[vasto-NATIVE] DOMContentLoaded at:', domReadyTime.toFixed(2) + 'ms');
        console.log('[vasto-NATIVE] Time from script load to DOMReady:', (domReadyTime - window._vasto_native_load_time).toFixed(2) + 'ms');
        initNativeAppEnhancements();
    });
} else {
    const domReadyTime = performance.now();
    console.log('[vasto-NATIVE] DOM already ready at:', domReadyTime.toFixed(2) + 'ms');
    initNativeAppEnhancements();
}
