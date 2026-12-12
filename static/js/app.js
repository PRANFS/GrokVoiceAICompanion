/**
 * Grok Voice AI Companion - Main Application
 * 
 * Integrates Live2D avatar with Grok voice API
 */

// Global instances
let avatar = null;            // the Live2D avatar (Live2DAvatar); kept for the whole session
let characterAvatar = null;   // the custom 2D character (CharacterAvatar), created on demand
let activeAvatar = null;      // whichever of the two is shown; receives lip sync and moods
let characterCreator = null;  // the Create Character modal (CharacterCreator)
let wsClient = null;
let isSessionActive = false;
let lipSyncValue = 0;
let selectedLanguage = 'en';
let currentBackgroundUrl = null;
const DYNAMIC_BG_KEY = 'dynamic_bg_enabled';
let dynamicBgEnabled = readDynamicBgEnabled();
const PIPELINE_REALTIME_AGENT = 'realtime_agent';
const PIPELINE_LOCAL_STT_TTS = 'local_stt_tts';
let currentPipelineMode = localStorage.getItem('pipeline_mode') || PIPELINE_REALTIME_AGENT;

// DOM Elements
const micButton = document.getElementById('mic-button');
const statusDot = document.getElementById('status-dot');
const statusText = document.getElementById('status-text');
const modelDropdown = document.getElementById('model-dropdown');
const loadCustomBtn = document.getElementById('load-custom-btn');
const customModelInput = document.getElementById('custom-model-input');
const transcriptPanel = document.getElementById('transcript-panel');
const transcriptContent = document.getElementById('transcript-content');
const volumeBars = document.querySelectorAll('.volume-bar');
const subtitleDisplay = document.getElementById('subtitle-display');
const subtitleText = document.getElementById('subtitle-text');
const dynamicBackground = document.getElementById('dynamic-background');
const dynamicBgToggle = document.getElementById('dynamic-bg-toggle');
const visionIndicator = document.getElementById('vision-indicator');
const modeRealtimeBtn = document.getElementById('mode-realtime-btn');
const modeLocalBtn = document.getElementById('mode-local-btn');
const pipelineModeDescription = document.getElementById('pipeline-mode-description');

// Personality Modal Elements
const personalityBtn = document.getElementById('personality-btn');
const personalityModal = document.getElementById('personality-modal');
const closeModalBtn = document.getElementById('close-modal-btn');
const personalityLanguageSelect = document.getElementById('personality-language-select');
const voiceGenderFilter = document.getElementById('voice-gender-filter');
const voiceSelect = document.getElementById('voice-select');
const instructionsTextarea = document.getElementById('instructions-textarea');
const cancelPersonalityBtn = document.getElementById('cancel-personality-btn');
const savePersonalityBtn = document.getElementById('save-personality-btn');

// Avatar selection (Live2D or a custom character)
const live2dCanvas = document.getElementById('live2d-canvas');
let characterCanvas = document.getElementById('character-canvas');  // replaced if its WebGL context is lost for good
const characterOptgroup = document.getElementById('character-optgroup');
const AVATAR_SELECTION_KEY = 'avatar_selection';
const CHARACTER_VALUE_PREFIX = 'character:';
let currentLive2DUrl = null;     // the Live2D model URL loaded (or loading) in `avatar`
let activeCharacterId = null;    // id of the character shown, or null while Live2D is shown
let pendingSelection = null;     // newest avatar selection not yet started
let selectionRunning = false;    // true while runSelectionQueue() works
let selectionPromise = Promise.resolve();
let dropdownSelection = null;    // the dropdown value that matches the requested avatar
let loadingCharacter = null;     // {id, player} while a character's player.load() runs

// Voice cache & gender filter state
let allVoices = [];
let currentGenderFilter = 'all';

// Language display names — populated dynamically from /config or /voices
let languageNames = {};

/**
 * Initialize the application
 */
async function init() {
    console.log('🚀 Initializing Grok Voice AI Companion...');

    // Load personality (language) and voice list early so selectedLanguage is correct
    await loadPersonalityAndVoices();

    applyPipelineModeUI();

    // Bind controls first so mode switching still works even if avatar loading is slow.
    setupEventListeners();

    // Initialize WebSocket client
    wsClient = new GrokWebSocketClient({
        wsUrl: `ws://${window.location.host}/ws`,
        
        onStateChange: (state) => {
            updateStatus(state);
        },
        
        onTranscript: (text, role, isFinal, englishText = null) => {
            if (isFinal) {
                addTranscript(text, role, englishText);
                
                // Vision trigger detection is handled inside the WebSocket client
                // (via _onUserTranscriptReceived) so the audio hold buffer works.
                // Show the indicator if a vision query was just triggered.
                if (role === 'user' && wsClient.visionPending) {
                    showVisionIndicator('Analyzing...');
                }
            } else {
                updateCurrentTranscript(text);
            }
        },
        
        onSpeakingChange: (speaking, type) => {
            if (type === 'assistant') {
                updateStatus(speaking ? 'speaking' : 'connected');
                if (!speaking) {
                    // Extra force-close when Grok finishes response
                    lipSyncValue = 0;
                    activeAvatar?.setLipSync(0);
                }
            }
        },
        
        onVolumeChange: (volume, type, vowel = null) => {
            console.log(`[App] onVolumeChange: volume=${volume.toFixed(2)}, type=${type}, vowel=${vowel}`);
            
            // Only animate avatar when AI is speaking, not when user speaks
            if (type === 'assistant') {
                // More responsive smoothing for faster lip sync
                lipSyncValue = lipSyncValue * 0.1 + volume * 0.9;
                
                console.log(`[App] Updating avatar lip sync: lipSyncValue=${lipSyncValue.toFixed(2)}, vowel=${vowel}`);
                // Pass vowel to avatar for proper mouth shape
                activeAvatar?.setLipSync(lipSyncValue, vowel);
            } else {
                console.log(`[App] Skipping avatar update (type=${type})`);
            }
            
            // Update volume bars for both user and assistant
            updateVolumeBars(volume);
        },
        
        onBackgroundUpdate: (imageUrl, topic) => {
            console.log(`[App] Background update: ${topic}`);
            updateBackground(imageUrl, topic);
        },
        
        onVisionResponse: (text) => {
            console.log(`[App] Vision response: ${text?.substring(0, 80)}`);
            hideVisionIndicator();
            // Speech and transcript lines are emitted through the normal response path.
        },

        // B7: the server's free-text mood. Live2D has no setMood, so only a character reacts.
        onMood: (mood) => {
            activeAvatar?.setMood?.(mood);
        },

        onError: (err) => {
            console.error('WebSocket error:', err);
            showError(err.error?.message || 'Connection error');
        }
    });

    // The Create Character modal works even while the avatar is still loading.
    initCharacterCreator();

    // Initialize Live2D Avatar after controls are ready.
    try {
        avatar = new Live2DAvatar('live2d-canvas');
        avatar.onLoad = () => {
            console.log('✅ Avatar loaded');
            // Live2D becomes the active avatar unless a character is shown or loading.
            if (!activeCharacterId && !characterAvatar) {
                activeAvatar = avatar;
            }
            if (currentPipelineMode === PIPELINE_REALTIME_AGENT) {
                micButton.disabled = false;
            }
        };
        avatar.onError = (error) => {
            console.error('Avatar error:', error);
            showError('Failed to load avatar');
        };

        // A saved Live2D choice that is still in the menu (not a character) is loaded first.
        const saved = readAvatarSelection();
        if (saved && !saved.startsWith(CHARACTER_VALUE_PREFIX) && hasLive2DOption(saved)) {
            modelDropdown.value = saved;
        }
        currentLive2DUrl = modelDropdown.value;
        dropdownSelection = currentLive2DUrl;
        live2dLoadPromise = avatar.loadModel(currentLive2DUrl);
        await live2dLoadPromise;
    } catch (error) {
        console.error('Failed to initialize avatar:', error);
        showError('Avatar failed to load. Voice controls are still available.');
    }

    // Fill "My Characters" and restore a saved character (does not block voice start-up).
    initCharacters().catch((error) => {
        console.error('Failed to initialize characters:', error);
    });

    if (currentPipelineMode === PIPELINE_LOCAL_STT_TTS) {
        await ensureLocalModeSession();
    }
}

/**
 * Setup event listeners
 */
function setupEventListeners() {
    // Mic button
    micButton.addEventListener('click', toggleConversation);

    // Pipeline mode buttons
    modeRealtimeBtn?.addEventListener('click', () => {
        setPipelineMode(PIPELINE_REALTIME_AGENT).catch((error) => {
            console.error('Failed to switch to realtime mode:', error);
            showError('Failed to switch mode');
        });
    });

    modeLocalBtn?.addEventListener('click', () => {
        setPipelineMode(PIPELINE_LOCAL_STT_TTS).catch((error) => {
            console.error('Failed to switch to local mode:', error);
            showError('Failed to switch mode');
        });
    });
    
    // Model dropdown: Live2D models and "My Characters"
    modelDropdown.addEventListener('change', () => {
        const value = modelDropdown.value;
        if (value.startsWith(CHARACTER_VALUE_PREFIX)) {
            selectCharacter(value.slice(CHARACTER_VALUE_PREFIX.length));
        } else {
            selectLive2D(value);
        }
    });

    // Custom model button
    loadCustomBtn.addEventListener('click', () => {
        customModelInput.click();
    });

    // Custom model input
    customModelInput.addEventListener('change', (e) => {
        const file = e.target.files[0];
        if (file) {
            const url = URL.createObjectURL(file);
            setCustomModelOption(url, file.name);
            selectLive2D(url);
        }
    });

    // Keyboard shortcut
    document.addEventListener('keydown', (e) => {
        // Don't trigger shortcuts when typing in input fields
        const activeElement = document.activeElement;
        const isTyping = activeElement.tagName === 'INPUT' ||
                         activeElement.tagName === 'TEXTAREA' ||
                         activeElement.isContentEditable;

        // Space never toggles the conversation while the character modal is open.
        if (e.code === 'Space' && !e.repeat && !isTyping && !isCharacterModalOpen()) {
            e.preventDefault();
            toggleConversation();
        }
        // Close modal with Escape key
        if (e.code === 'Escape' && !personalityModal.classList.contains('hidden')) {
            closePersonalityModal();
        }
        if (e.code === 'Escape' && isCharacterModalOpen()) {
            characterCreator.close();
        }
    });
    
    // Personality modal event listeners
    personalityBtn.addEventListener('click', openPersonalityModal);
    closeModalBtn.addEventListener('click', closePersonalityModal);
    cancelPersonalityBtn.addEventListener('click', closePersonalityModal);
    savePersonalityBtn.addEventListener('click', savePersonality);

    // Gender filter buttons
    if (voiceGenderFilter) {
        voiceGenderFilter.querySelectorAll('.gender-btn').forEach(btn => {
            btn.addEventListener('click', () => {
                voiceGenderFilter.querySelectorAll('.gender-btn').forEach(b => b.classList.remove('active'));
                btn.classList.add('active');
                currentGenderFilter = btn.dataset.gender;
                populateVoiceSelect();
            });
        });
    }

    // Personality language change → re-filter voices
    if (personalityLanguageSelect) {
        personalityLanguageSelect.addEventListener('change', () => {
            populateVoiceSelect();
        });
    }
    
    // Dynamic background toggle (saved in localStorage; on by default)
    if (dynamicBgToggle) {
        dynamicBgToggle.checked = dynamicBgEnabled;
        dynamicBgToggle.addEventListener('change', () => {
            dynamicBgEnabled = dynamicBgToggle.checked;
            saveDynamicBgEnabled(dynamicBgEnabled);
            console.log(`🖼️ Dynamic backgrounds: ${dynamicBgEnabled ? 'ON' : 'OFF'}`);
            if (isSessionActive && wsClient) {
                wsClient.sendDynamicBgToggle(dynamicBgEnabled);
            }
        });
    }
    
    // Close modal when clicking outside
    personalityModal.addEventListener('click', (e) => {
        if (e.target === personalityModal) {
            closePersonalityModal();
        }
    });
}

/**
 * Apply UI state for selected pipeline mode.
 */
function applyPipelineModeUI() {
    const isLocalMode = currentPipelineMode === PIPELINE_LOCAL_STT_TTS;

    modeRealtimeBtn?.classList.toggle('active', !isLocalMode);
    modeLocalBtn?.classList.toggle('active', isLocalMode);

    if (isLocalMode) {
        selectedLanguage = 'en';
        micButton.classList.add('hidden');
        micButton.disabled = true;
        if (pipelineModeDescription) {
            pipelineModeDescription.textContent =
                'Moonshine STT + Grok chat + Grok streaming TTS (English only)';
        }
    } else {
        micButton.classList.remove('hidden');
        micButton.disabled = false;
        if (pipelineModeDescription) {
            pipelineModeDescription.textContent = 'Realtime Grok Voice Agent mode';
        }
    }
}

/**
 * Switch between realtime and local pipeline modes.
 */
async function setPipelineMode(mode) {
    if (mode !== PIPELINE_REALTIME_AGENT && mode !== PIPELINE_LOCAL_STT_TTS) {
        return;
    }

    if (mode === currentPipelineMode) {
        if (mode === PIPELINE_LOCAL_STT_TTS) {
            await ensureLocalModeSession();
        }
        return;
    }

    currentPipelineMode = mode;
    localStorage.setItem('pipeline_mode', currentPipelineMode);

    if (isSessionActive) {
        stopConversation();
    }

    applyPipelineModeUI();

    if (!wsClient) {
        console.warn('WebSocket client not ready yet; deferring mode connection.');
        return;
    }

    if (currentPipelineMode === PIPELINE_LOCAL_STT_TTS) {
        await ensureLocalModeSession();
    } else {
        updateStatus('disconnected');
    }
}

/**
 * Ensure local mode is actively listening.
 */
async function ensureLocalModeSession() {
    if (currentPipelineMode !== PIPELINE_LOCAL_STT_TTS || isSessionActive || !wsClient) {
        return;
    }

    await startConversation({ autoStarted: true });
}

/**
 * Toggle conversation on/off (realtime mode only).
 */
async function toggleConversation() {
    if (currentPipelineMode === PIPELINE_LOCAL_STT_TTS) {
        return;
    }

    if (isSessionActive) {
        stopConversation();
    } else {
        await startConversation();
    }
}

/**
 * Start conversation.
 */
async function startConversation({ autoStarted = false } = {}) {
    try {
        updateStatus('connecting');

        if (!wsClient) {
            showError('Connection is still initializing. Please try again.');
            updateStatus('disconnected');
            return;
        }

        // Local mode is currently English-only.
        if (currentPipelineMode === PIPELINE_LOCAL_STT_TTS) {
            selectedLanguage = 'en';
        }
        // selectedLanguage is already set from personality on init

        await wsClient.connect(selectedLanguage, currentPipelineMode);

        const success = await wsClient.startAudioCapture();
        if (success) {
            isSessionActive = true;

            wsClient.sendDynamicBgToggle(dynamicBgEnabled);
            if (currentPipelineMode === PIPELINE_REALTIME_AGENT) {
                micButton.classList.remove('inactive');
                micButton.classList.add('active');
                micButton.textContent = '🎤';
            }

            if (!autoStarted) {
                clearTranscripts();
            }
            updateStatus('connected');
        }
    } catch (error) {
        console.error('Failed to start conversation:', error);
        showError('Failed to start. Is the backend running?');
        updateStatus('disconnected');
    }
}

/**
 * Stop conversation.
 */
function stopConversation() {
    if (wsClient) {
        wsClient.stopAudioCapture();
        wsClient.disconnect();
    }

    isSessionActive = false;
    micButton.classList.remove('active');
    micButton.classList.add('inactive');
    micButton.textContent = '🎙️';

    updateStatus('disconnected');
    lipSyncValue = 0;
    activeAvatar?.setLipSync(0);
}

/**
 * Update status display.
 */
function updateStatus(state) {
    statusDot.className = '';
    const isLocalMode = currentPipelineMode === PIPELINE_LOCAL_STT_TTS;

    switch (state) {
        case 'disconnected':
            statusDot.classList.add('disconnected');
            statusText.textContent = isLocalMode
                ? 'STT/TTS mode paused. Reconnect by selecting STT/TTS.'
                : 'Click microphone to start';
            break;
        case 'connecting':
            statusDot.classList.add('connecting');
            statusText.textContent = isLocalMode
                ? 'Starting Moonshine STT/TTS pipeline...'
                : 'Connecting...';
            break;
        case 'connected':
            statusDot.classList.add('connected');
            statusText.textContent = isLocalMode
                ? 'Always listening (STT/TTS, English only)'
                : (isSessionActive ? 'Listening...' : 'Connected');
            break;
        case 'speaking':
            statusDot.classList.add('speaking');
            statusText.textContent = isLocalMode ? 'AI Speaking (STT/TTS mode)...' : 'AI Speaking...';
            break;
    }
}

/**
 * Update volume bars
 */
function updateVolumeBars(volume) {
    volumeBars.forEach((bar, index) => {
        const threshold = (index + 1) / volumeBars.length;
        if (volume >= threshold * 0.8) {
            bar.classList.add('active');
        } else {
            bar.classList.remove('active');
        }
    });
}

/**
 * Update dynamic background image
 */
function updateBackground(imageUrl, topic) {
    if (!imageUrl || !dynamicBackground) return;
    
    // Don't update if it's the same image
    if (currentBackgroundUrl === imageUrl) return;
    
    currentBackgroundUrl = imageUrl;
    
    // Preload the image
    const img = new Image();
    img.onload = () => {
        // Fade transition
        dynamicBackground.style.opacity = '0';
        
        setTimeout(() => {
            dynamicBackground.style.backgroundImage = `url(${imageUrl})`;
            dynamicBackground.style.opacity = '1';
            
            // Show topic indicator briefly
            showBackgroundNotification(topic);
        }, 500);
    };
    img.onerror = () => {
        console.error('Failed to load background image:', imageUrl);
    };
    img.src = imageUrl;
}

/**
 * Show a notification when background changes
 */
function showBackgroundNotification(topic) {
    const notification = document.getElementById('background-notification');
    if (!notification) return;
    
    notification.textContent = `🎨 Mood: ${topic}`;
    notification.classList.remove('hidden');
    notification.classList.add('show');
    
    setTimeout(() => {
        notification.classList.remove('show');
        setTimeout(() => {
            notification.classList.add('hidden');
        }, 500);
    }, 3000);
}

/**
 * Add transcript line
 */
function addTranscript(text, role, englishText = null) {
    transcriptPanel.classList.remove('hidden');
    
    // Remove the streaming transcript element to avoid duplication
    if (role === 'assistant') {
        const current = transcriptContent.querySelector('.current-transcript');
        if (current) current.remove();
    }
    
    const line = document.createElement('p');
    line.className = `transcript-line ${role}`;
    
    if (selectedLanguage !== 'en' && role === 'assistant' && englishText) {
        // Show English translation with original language below
        line.innerHTML = `<strong>AI:</strong> ${englishText}
            <span class="language-tag">${languageNames[selectedLanguage]}</span>
            <span class="original-text">${text}</span>`;
    } else {
        line.innerHTML = `<strong>${role === 'user' ? 'You:' : 'AI:'}</strong> ${text}`;
    }
    
    transcriptContent.appendChild(line);
    transcriptPanel.scrollTop = transcriptPanel.scrollHeight;
}

/**
 * Update current (streaming) transcript
 */
function updateCurrentTranscript(text) {
    transcriptPanel.classList.remove('hidden');
    
    let current = transcriptContent.querySelector('.current-transcript');
    if (!current) {
        current = document.createElement('p');
        current.className = 'transcript-line assistant current-transcript';
        current.style.opacity = '0.7';
        transcriptContent.appendChild(current);
    }
    
    // Just show the text in the transcript panel (no subtitles)
    current.innerHTML = `<strong>AI:</strong> ${text}`;
    transcriptPanel.scrollTop = transcriptPanel.scrollHeight;
}

/**
 * Clear transcripts
 */
function clearTranscripts() {
    transcriptContent.innerHTML = '';
    transcriptPanel.classList.add('hidden');
}

/**
 * Show vision processing indicator
 */
function showVisionIndicator(text) {
    if (visionIndicator) {
        visionIndicator.textContent = `👁️ ${text}`;
        visionIndicator.classList.remove('hidden');
        visionIndicator.classList.add('show');
    }
}

/**
 * Hide vision processing indicator
 */
function hideVisionIndicator() {
    if (visionIndicator) {
        visionIndicator.classList.remove('show');
        setTimeout(() => visionIndicator.classList.add('hidden'), 500);
    }
}

/**
 * Show error message
 */
function showError(message) {
    const toast = document.getElementById('error-toast');
    toast.textContent = '⚠️ ' + message;
    toast.classList.remove('hidden');
    
    setTimeout(() => {
        toast.classList.add('hidden');
    }, 5000);
}

/**
 * Load personality settings and voices on startup.
 */
async function loadPersonalityAndVoices() {
    try {
        // Fetch personality + voices in parallel
        const [personalityRes, voicesRes] = await Promise.all([
            fetch('/personality'),
            fetch('/voices')
        ]);

        if (personalityRes.ok) {
            const pData = await personalityRes.json();
            selectedLanguage = pData.language || 'en';
            console.log(`🌐 Loaded personality language: ${selectedLanguage}`);
        }

        if (voicesRes.ok) {
            const vData = await voicesRes.json();
            allVoices = vData.voices || [];
            if (vData.languages) {
                languageNames = vData.languages;
            }
            console.log(`🎤 Loaded ${allVoices.length} voices, ${Object.keys(languageNames).length} languages`);
        }
    } catch (error) {
        console.error('Failed to load personality/voices:', error);
        // Fallback: keep defaults
    }
}

/**
 * Populate the voice <select> based on selected language + gender filter.
 */
function populateVoiceSelect() {
    if (!voiceSelect || !personalityLanguageSelect) return;

    const selectedLang = personalityLanguageSelect.value;
    const isEnglish = selectedLang === 'en';

    // Filter voices
    let filtered = allVoices.filter(v => {
        // Multilingual voices always appear for any language
        if (v.multilingual) return true;
        // English language shows both multilingual + English-specific voices
        if (isEnglish && v.base_language === 'en') return true;
        // Other languages: show voices matching that base_language
        if (!isEnglish && v.base_language === selectedLang) return true;
        return false;
    });

    // Apply gender filter
    if (currentGenderFilter === 'male') {
        filtered = filtered.filter(v => v.gender === 'male');
    } else if (currentGenderFilter === 'female') {
        filtered = filtered.filter(v => v.gender === 'female');
    }

    // Populate dropdown
    voiceSelect.innerHTML = '';
    if (filtered.length === 0) {
        voiceSelect.innerHTML = '<option value="">-- No voices match --</option>';
        return;
    }

    filtered.forEach(v => {
        const opt = document.createElement('option');
        opt.value = v.id;
        opt.textContent = `${v.name} (${v.gender === 'male' ? '♂' : '♀'} ${v.language})`;
        voiceSelect.appendChild(opt);
    });
}

/**
 * Populate the language <select> in the personality modal.
 */
function populateLanguageSelect() {
    if (!personalityLanguageSelect) return;

    personalityLanguageSelect.innerHTML = '';
    const langEntries = Object.entries(languageNames);
    if (langEntries.length === 0) {
        // Fallback
        const fallback = { en: 'English', ja: 'Japanese', ko: 'Korean', zh: 'Chinese', es: 'Spanish', fr: 'French', de: 'German' };
        Object.entries(fallback).forEach(([code, name]) => {
            const opt = document.createElement('option');
            opt.value = code;
            opt.textContent = name;
            personalityLanguageSelect.appendChild(opt);
        });
    } else {
        langEntries.forEach(([code, name]) => {
            const opt = document.createElement('option');
            opt.value = code;
            opt.textContent = name;
            personalityLanguageSelect.appendChild(opt);
        });
    }
}

/**
 * Open personality modal and load current settings
 */
async function openPersonalityModal() {
    try {
        // If voices not loaded yet, fetch now
        if (allVoices.length === 0) {
            const vRes = await fetch('/voices');
            if (vRes.ok) {
                const vData = await vRes.json();
                allVoices = vData.voices || [];
                if (vData.languages) languageNames = vData.languages;
            }
        }

        populateLanguageSelect();

        // Lock language for STT/TTS mode
        const isLocalMode = currentPipelineMode === PIPELINE_LOCAL_STT_TTS;
        if (personalityLanguageSelect) {
            personalityLanguageSelect.disabled = isLocalMode;
            if (isLocalMode) {
                personalityLanguageSelect.value = 'en';
            } else {
                personalityLanguageSelect.value = selectedLanguage;
            }
        }

        // Reset gender filter
        currentGenderFilter = 'all';
        if (voiceGenderFilter) {
            voiceGenderFilter.querySelectorAll('.gender-btn').forEach(b => b.classList.remove('active'));
            const allBtn = voiceGenderFilter.querySelector('[data-gender="all"]');
            if (allBtn) allBtn.classList.add('active');
        }

        // Fetch current personality settings
        const response = await fetch('/personality');
        const data = await response.json();

        // Populate voice dropdown based on current language + gender
        populateVoiceSelect();

        // Select the current voice (or first available)
        if (data.voice && allVoices.some(v => v.id === data.voice.toLowerCase())) {
            voiceSelect.value = data.voice.toLowerCase();
        } else if (voiceSelect.options.length > 0) {
            voiceSelect.selectedIndex = 0;
        }

        instructionsTextarea.value = data.instructions;

        // Show modal
        personalityModal.classList.remove('hidden');
    } catch (error) {
        console.error('Failed to load personality settings:', error);
        showError('Failed to load personality settings');
    }
}

/**
 * Close personality modal
 */
function closePersonalityModal() {
    personalityModal.classList.add('hidden');
}

/**
 * Save personality settings
 */
async function savePersonality() {
    const voice = voiceSelect.value;
    const language = personalityLanguageSelect?.value || 'en';
    const instructions = instructionsTextarea.value.trim();

    if (!voice) {
        showError('Please select a voice');
        return;
    }

    if (!instructions) {
        showError('Instructions cannot be empty');
        return;
    }

    savePersonalityBtn.disabled = true;
    savePersonalityBtn.textContent = 'Saving...';

    try {
        const response = await fetch('/personality', {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json'
            },
            body: JSON.stringify({
                voice: voice,
                language: language,
                instructions: instructions
            })
        });

        const data = await response.json();

        if (data.success) {
            console.log('✅ Personality saved:', data);
            // Update selectedLanguage so next conversation uses it
            selectedLanguage = language;
            closePersonalityModal();

            // Show success message
            const toast = document.getElementById('error-toast');
            toast.textContent = '✅ Personality saved! Restart conversation to apply.';
            toast.style.background = 'rgba(107, 203, 119, 0.9)';
            toast.classList.remove('hidden');
            setTimeout(() => {
                toast.classList.add('hidden');
                toast.style.background = '';
            }, 3000);
        } else {
            showError(data.error || 'Failed to save personality');
        }
    } catch (error) {
        console.error('Failed to save personality:', error);
        showError('Failed to save personality settings');
    } finally {
        savePersonalityBtn.disabled = false;
        savePersonalityBtn.textContent = '💾 Save';
    }
}

// ======================================================================
// Custom characters (plan B6-B8): avatar switching, "My Characters", notices
// ======================================================================

let live2dLoadPromise = Promise.resolve();  // the newest Live2D loadModel() call
let optgroupRefreshSeq = 0;
const readyNotices = new Map();             // character id -> its "Use now" notice

function dismissReadyNotice(id) {
    const notice = readyNotices.get(id);
    if (notice) {
        readyNotices.delete(id);
        notice.dismiss();
    }
}

/**
 * Show a notice in the bottom-left stack. All text goes in with textContent.
 * @param {string} message
 * @param {{kind?: 'info'|'success'|'error', durationMs?: number,
 *          action?: {label: string, onClick: () => void}}} [options]
 */
function showNotice(message, { kind = 'info', durationMs = 6000, action = null } = {}) {
    const stack = document.getElementById('notice-stack');
    if (!stack) {
        if (kind === 'error') showError(message); else console.log(message);
        return null;
    }
    const notice = document.createElement('div');
    notice.className = `notice notice-${kind}`;
    notice.setAttribute('role', kind === 'error' ? 'alert' : 'status');

    const text = document.createElement('span');
    text.className = 'notice-text';
    text.textContent = String(message);
    notice.appendChild(text);

    let timer = null;
    const dismiss = () => {
        clearTimeout(timer);
        notice.remove();
    };
    if (action && action.label && typeof action.onClick === 'function') {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'notice-action';
        button.textContent = action.label;
        button.addEventListener('click', () => {
            dismiss();
            action.onClick();
        });
        notice.appendChild(button);
    }
    const close = document.createElement('button');
    close.type = 'button';
    close.className = 'notice-close';
    close.setAttribute('aria-label', 'Dismiss');
    close.textContent = '×';
    close.addEventListener('click', dismiss);
    notice.appendChild(close);

    stack.appendChild(notice);
    while (stack.children.length > 4) {
        stack.firstElementChild.remove();
    }
    if (durationMs > 0) {
        timer = setTimeout(dismiss, durationMs);
    }
    return { dismiss };
}

function isCharacterModalOpen() {
    return !!(characterCreator && characterCreator.isOpen);
}

/** The saved dynamic-background choice; true unless the user turned it off. */
function readDynamicBgEnabled() {
    try {
        return localStorage.getItem(DYNAMIC_BG_KEY) !== 'false';
    } catch (error) {
        return true;
    }
}

function saveDynamicBgEnabled(enabled) {
    try {
        localStorage.setItem(DYNAMIC_BG_KEY, enabled ? 'true' : 'false');
    } catch (error) {
        console.warn('Could not save the dynamic background setting:', error);
    }
}

function readAvatarSelection() {
    try {
        return localStorage.getItem(AVATAR_SELECTION_KEY);
    } catch (error) {
        return null;
    }
}

function saveAvatarSelection(value) {
    if (!value) return;
    // Object URLs of custom Live2D files do not survive a reload; store the default instead.
    const stored = value.startsWith('blob:') ? defaultLive2DUrl() : value;
    if (!stored) return;
    try {
        localStorage.setItem(AVATAR_SELECTION_KEY, stored);
    } catch (error) {
        console.warn('Could not save the avatar selection:', error);
    }
}

/** True if `value` is a Live2D entry of the menu (not a character). */
function hasLive2DOption(value) {
    return Array.from(modelDropdown.options).some(
        (option) => option.value === value && option.parentElement === modelDropdown
    );
}

/** The first built-in Live2D model of the menu (Kei). */
function defaultLive2DUrl() {
    const option = modelDropdown.querySelector(':scope > option:not(#custom-model-option)');
    return option ? option.value : null;
}

/** Keep one menu entry for the last custom Live2D file so the menu matches what is shown. */
function setCustomModelOption(url, fileName) {
    let option = document.getElementById('custom-model-option');
    if (!option) {
        option = document.createElement('option');
        option.id = 'custom-model-option';
        const before = characterOptgroup && characterOptgroup.parentElement === modelDropdown
            ? characterOptgroup
            : null;
        modelDropdown.insertBefore(option, before);
    }
    option.value = url;
    option.textContent = `📁 ${fileName}`;
}

/** Make the menu show the requested (or active) avatar when that entry exists. */
function syncDropdown() {
    const wanted = dropdownSelection;
    if (wanted && Array.from(modelDropdown.options).some((option) => option.value === wanted)) {
        modelDropdown.value = wanted;
    }
}

/**
 * Refill the "My Characters" group from GET /characters (ready characters only).
 * Returns the full list of summaries, or null when it could not be loaded.
 */
async function refreshCharacterOptgroup() {
    if (!characterOptgroup || typeof CharacterApi === 'undefined') return null;
    const seq = ++optgroupRefreshSeq;
    let list;
    try {
        list = await CharacterApi.listCharacters();
    } catch (error) {
        console.warn('Could not load the character list:', error.message);
        return null;
    }
    if (seq !== optgroupRefreshSeq) return list; // a newer refresh owns the menu
    const options = list
        .filter((c) => c && c.status === 'ready' && CharacterApi.isValidId(c.id))
        .map((c) => {
            const option = document.createElement('option');
            option.value = CHARACTER_VALUE_PREFIX + c.id;
            option.textContent = (typeof c.name === 'string' && c.name.trim()) || 'Unnamed character';
            return option;
        });
    characterOptgroup.replaceChildren(...options);
    characterOptgroup.hidden = options.length === 0;
    syncDropdown();
    return list;
}

/** Create the Create Character modal controller (character-creator.js). */
function initCharacterCreator() {
    if (typeof CharacterCreator !== 'function') {
        console.error('character-creator.js did not load: creating characters is unavailable.');
        return;
    }
    try {
        characterCreator = new CharacterCreator({
            notify: (message, options) => showNotice(message, options),
            onCharactersChanged: () => {
                refreshCharacterOptgroup();
            },
            onCharacterDeleted: handleCharacterDeleted,
            onMergeNeckChanged: handleMergeNeckChanged,
            onTuningImported: handleTuningImported,
            onTuningRemoved: handleTuningRemoved,
            activeModelId: shownCharacterModelId,
        });
    } catch (error) {
        console.error('Failed to set up the Create Character modal:', error);
    }
}

/**
 * After Live2D has loaded: fill "My Characters", resume watching characters
 * still being made, and restore a saved character if it is still ready.
 */
async function initCharacters() {
    const list = await refreshCharacterOptgroup();
    if (!Array.isArray(list)) return;
    characterCreator?.start(list);

    const saved = readAvatarSelection();
    if (!saved || !saved.startsWith(CHARACTER_VALUE_PREFIX)) return;
    if (selectionRunning || activeCharacterId) return; // the user already chose something
    const id = saved.slice(CHARACTER_VALUE_PREFIX.length);
    const entry = list.find((c) => c && c.id === id);
    if (entry && entry.status === 'ready') {
        console.log(`🧑‍🎨 Restoring saved character ${id}`);
        await selectCharacter(id);
    } else if (!entry) {
        console.log(`Saved character ${id} no longer exists; staying on Live2D.`);
        saveAvatarSelection(currentLive2DUrl || defaultLive2DUrl());
    }
}

/** Show a custom character (by id). A newer selection always wins. */
function selectCharacter(id, { force = false } = {}) {
    return requestAvatarSelection({ kind: 'character', id, force });
}

/** Show a Live2D model (by URL). A newer selection always wins. */
function selectLive2D(url) {
    return requestAvatarSelection({ kind: 'live2d', url });
}

/**
 * Selections run one at a time so two loads never share the canvas. While one
 * runs, only the newest request waits; older waiting requests are dropped.
 */
function requestAvatarSelection(selection) {
    pendingSelection = selection;
    dropdownSelection = selection.kind === 'character'
        ? CHARACTER_VALUE_PREFIX + selection.id
        : (selection.url || defaultLive2DUrl());
    syncDropdown();
    cancelSupersededCharacterLoad(selection);
    if (!selectionRunning) {
        selectionRunning = true;
        selectionPromise = runSelectionQueue();
    }
    return selectionPromise;
}

async function runSelectionQueue() {
    try {
        while (pendingSelection) {
            const selection = pendingSelection;
            pendingSelection = null;
            try {
                if (selection.kind === 'character') {
                    await activateCharacter(selection.id, selection.force);
                } else {
                    await activateLive2D(selection.url);
                }
            } catch (error) {
                console.error('Avatar selection failed:', error);
            }
        }
    } finally {
        selectionRunning = false;
    }
    dropdownSelection = activeCharacterId
        ? CHARACTER_VALUE_PREFIX + activeCharacterId
        : (currentLive2DUrl || defaultLive2DUrl());
    syncDropdown();
}

/**
 * A newer selection makes the character load in flight pointless: cancel it
 * (destroy() makes its load() reject with AbortError) so the queue moves on at
 * once instead of first downloading and parsing the abandoned PSD. Picking the
 * same character again (without force) lets its load finish.
 */
function cancelSupersededCharacterLoad(selection) {
    const loading = loadingCharacter;
    if (!loading || characterAvatar !== loading.player) return;
    if (selection.kind === 'character' && selection.id === loading.id && !selection.force) return;
    console.log(`Cancelling the load of character ${loading.id}: a newer avatar was chosen.`);
    disposeCharacterAvatar();
}

/** Stop and free the character player (GPU memory, worker, listeners). */
function disposeCharacterAvatar() {
    const previous = characterAvatar;
    characterAvatar = null;
    activeCharacterId = null;
    if (previous && activeAvatar === previous) activeAvatar = null;
    if (!previous) return;
    try {
        previous.hide();
    } catch (error) {
        console.warn('Character hide failed:', error);
    }
    try {
        previous.destroy();
    } catch (error) {
        console.warn('Character destroy failed:', error);
    }
    characterCanvas?.classList.add('hidden');
}

/**
 * The character canvas keeps one WebGL context for the life of the page.
 * CharacterAvatar keeps it restorable, but if the browser refused to restore
 * it, a fresh <canvas> gets a fresh context, so the next character can load.
 */
function characterCanvasWithLiveContext() {
    let gl = null;
    try {
        gl = characterCanvas.getContext('webgl', CharacterAvatar.GL_ATTRIBUTES);
    } catch (error) {
        gl = null;
    }
    if (!gl || !gl.isContextLost()) return characterCanvas;
    console.warn('The character canvas lost its WebGL context; replacing it with a fresh canvas.');
    const fresh = characterCanvas.cloneNode(false);
    characterCanvas.replaceWith(fresh);
    characterCanvas = fresh;
    return fresh;
}

async function activateCharacter(id, force) {
    if (!force && activeCharacterId === id && characterAvatar && activeAvatar === characterAvatar) {
        return;
    }
    const fallbackUrl = currentLive2DUrl || defaultLive2DUrl();
    let player = null;
    try {
        if (typeof CharacterApi === 'undefined' || !CharacterApi.isValidId(id)) {
            throw new Error(`Not a valid character id: ${id}`);
        }
        if (typeof CharacterAvatar !== 'function') {
            throw new Error('CharacterAvatar is not available (static/js/character-avatar.js did not load).');
        }
        const record = await CharacterApi.getCharacter(id);
        if (pendingSelection) {
            // A newer selection arrived meanwhile: leave the stage as it is.
            console.log(`Character ${id} was superseded before loading.`);
            return;
        }
        if (!record || record.status !== 'ready') {
            const error = new Error(`Character ${id} is not ready (status: ${record && record.status}).`);
            error.userMessage = 'This character is not ready yet.';
            throw error;
        }
        const name = (typeof record.name === 'string' && record.name.trim()) || 'This character';

        // Free the previous character, then pause and hide Live2D.
        disposeCharacterAvatar();
        if (avatar) {
            try {
                avatar.setLipSync(0);
                avatar.pause?.();
            } catch (error) {
                console.warn('Live2D pause failed:', error);
            }
        }
        live2dCanvas?.classList.add('hidden');
        activeAvatar = null;

        player = new CharacterAvatar(characterCanvasWithLiveContext());
        characterAvatar = player;
        player.onLoad = () => {
            console.log(`✅ Character loaded: ${id}`);
            if (currentPipelineMode === PIPELINE_REALTIME_AGENT) {
                micButton.disabled = false;
            }
        };
        player.onError = (error) => {
            console.error('Character avatar error:', error);
            // Load failures arrive through the rejected load() below. An error while
            // this player is on screen means it can no longer draw (a graphics reset
            // it could not recover from): say so and show Live2D instead of a blank stage.
            if (characterAvatar !== player || activeAvatar !== player) return;
            showNotice((error && error.userMessage) || CharacterAvatar.MESSAGES.redraw, {
                kind: 'error',
                durationMs: 10000,
            });
            selectLive2D(currentLive2DUrl || defaultLive2DUrl());
        };

        // Tuning (B8) is fetched only when the record lists it, so an untuned character
        // causes no 404; the query string stops the browser reusing an older import.
        const hasSettings = !!(record.files && record.files.rig_settings);
        const loading = { id, player };
        loadingCharacter = loading;
        let result;
        try {
            result = await player.load({
                id,
                psdUrl: CharacterApi.psdUrl(id),
                settingsUrl: hasSettings ? `${CharacterApi.settingsUrl(id)}?v=${Date.now()}` : null,
                mergeNeck: !!(record.rig && record.rig.merge_neck),
            });
        } finally {
            if (loadingCharacter === loading) loadingCharacter = null;
        }
        if (characterAvatar !== player) {
            throw new Error('The character player was replaced while loading.');
        }
        player.show();
        activeCharacterId = id;
        activeAvatar = player;
        dismissReadyNotice(id);
        lipSyncValue = 0;
        dropdownSelection = CHARACTER_VALUE_PREFIX + id;
        saveAvatarSelection(dropdownSelection);

        const settings = result && result.settings;
        if (settings === 'mismatch') {
            showNotice(`The saved tuning for “${name}” belongs to a different PSD, so it was not applied.`, {
                kind: 'error',
                durationMs: 10000,
            });
        } else if (settings === 'invalid') {
            showNotice(`The saved tuning for “${name}” could not be read, so it was not applied.`, {
                kind: 'error',
                durationMs: 10000,
            });
        }
    } catch (error) {
        if (error && (error.aborted || error.name === 'AbortError')) {
            // The player cancelled this load because it was destroyed or reloaded; not a failure.
            console.log(`Character load for ${id} was cancelled.`);
            if (player && characterAvatar === player) disposeCharacterAvatar();
            if (!pendingSelection && !characterAvatar) await activateLive2D(fallbackUrl);
            return;
        }
        console.error(`Failed to load character ${id}:`, error);
        if (player && characterAvatar !== player) {
            try {
                player.destroy();
            } catch (destroyError) {
                console.warn('Character destroy failed:', destroyError);
            }
        }
        disposeCharacterAvatar();
        showNotice((error && error.userMessage) || 'This character could not be loaded.', {
            kind: 'error',
            durationMs: 8000,
        });
        if (!pendingSelection) {
            await activateLive2D(fallbackUrl);
        }
    }
}

async function activateLive2D(url) {
    const target = url || currentLive2DUrl || defaultLive2DUrl();
    disposeCharacterAvatar();
    live2dCanvas?.classList.remove('hidden');
    if (!avatar) {
        activeAvatar = null;
        saveAvatarSelection(target);
        return;
    }
    try {
        avatar.resume?.();
    } catch (error) {
        console.error('Live2D resume failed:', error);
    }
    await live2dLoadPromise;
    if (target && (target !== currentLive2DUrl || !avatar.model)) {
        currentLive2DUrl = target;
        live2dLoadPromise = avatar.loadModel(target);
        await live2dLoadPromise;
    }
    activeAvatar = avatar;
    saveAvatarSelection(target);
}

/** character-creator.js calls this when a character it watches becomes ready. */
window.onCharacterReady = async function onCharacterReady(id) {
    const list = await refreshCharacterOptgroup();
    const entry = Array.isArray(list) ? list.find((c) => c && c.id === id) : null;
    const name = (entry && typeof entry.name === 'string' && entry.name.trim()) || 'Your character';
    dismissReadyNotice(id);
    const notice = showNotice(`“${name}” is ready.`, {
        kind: 'success',
        durationMs: 20000,
        action: {
            label: 'Use now',
            onClick: () => {
                readyNotices.delete(id);
                characterCreator?.close();
                selectCharacter(id);
            },
        },
    });
    if (notice) readyNotices.set(id, notice);
};

function handleCharacterDeleted(id) {
    dismissReadyNotice(id);
    const value = CHARACTER_VALUE_PREFIX + id;
    const pendingIsDeleted = pendingSelection && pendingSelection.kind === 'character' && pendingSelection.id === id;
    if (activeCharacterId === id || dropdownSelection === value || pendingIsDeleted) {
        selectLive2D(currentLive2DUrl || defaultLive2DUrl());
    }
    if (readAvatarSelection() === value) {
        saveAvatarSelection(currentLive2DUrl || defaultLive2DUrl());
    }
}

function handleMergeNeckChanged(id, mergeNeck) {
    if (activeCharacterId !== id) return;
    showNotice(mergeNeck
        ? 'Reloading the character with the neck seam fix…'
        : 'Reloading the character without the neck seam fix…', { kind: 'info', durationMs: 4000 });
    selectCharacter(id, { force: true });
}

/**
 * B8: the PSD fingerprint (RigRuntime.fingerprint of layers.psd) of character
 * `id` if it is the one on screen, else null; the creator then computes it
 * from the file. Used to check a tuning file before it is stored.
 */
function shownCharacterModelId(id) {
    if (activeCharacterId !== id || !characterAvatar || activeAvatar !== characterAvatar) return null;
    if (characterAvatar.characterId !== id) return null;
    const modelId = characterAvatar.core && characterAvatar.core.modelId;
    return typeof modelId === 'string' && modelId ? modelId : null;
}

/** B8: the imported tuning was removed on the server; reload the character if it is shown. */
function handleTuningRemoved(id) {
    if (activeCharacterId !== id) return;
    showNotice('Reloading the character without the imported tuning…', { kind: 'info', durationMs: 4000 });
    selectCharacter(id, { force: true });
}

/** B8: checked settings were stored on the server; apply them now if that character is shown. */
function handleTuningImported(id, settings) {
    if (activeCharacterId !== id || !characterAvatar || activeAvatar !== characterAvatar) {
        showNotice('Tuning imported. It is used the next time this character loads.', { kind: 'success' });
        return;
    }
    let result;
    try {
        result = characterAvatar.applySettings(settings);
    } catch (error) {
        console.error('applySettings failed:', error);
        result = { ok: false, reason: 'error' };
    }
    if (result && result.ok) {
        showNotice('Tuning imported and applied.', { kind: 'success' });
    } else if (result && result.reason === 'model-mismatch') {
        showNotice('These tuning settings belong to a different PSD.', { kind: 'error', durationMs: 10000 });
    } else {
        const reason = result && result.reason;
        let detail = 'an unexpected error occurred (details are in the browser console).';
        if (reason === 'format') detail = 'the file is not an Anime2.5DRig settings export.';
        else if (reason === 'invalid') detail = 'the settings are not valid.';
        console.warn('Tuning not applied:', result);
        showNotice(`The tuning was saved but could not be applied: ${detail}`, { kind: 'error', durationMs: 10000 });
    }
}

// Initialize on page load
document.addEventListener('DOMContentLoaded', init);
