#include <ogc/lwp.h>
#include <aesndlib.h>

#include <unistd.h>

static lwp_t async_thread = LWP_THREAD_NULL;
static lwp_t audio_thread = LWP_THREAD_NULL;
static lwpq_t audio_queue = LWP_TQUEUE_NULL;
static volatile bool thread_running = false;
// (Plus) Set by the threads as they finish, so Release() and HandleStreamLoad() know
// whether there is anything to wait for (a finished libogc thread's handle is freed,
// and may be handed to a new thread, so joining it later is not safe).
static volatile bool audio_thread_done = true;
static volatile bool async_running     = false;

static AESNDPB *aesnd_pb = NULL;

#define BUFFER_SIZE (DSP_STREAMBUFFER_SIZE)
static s16 audio_buffer[BUFFER_SIZE] __attribute__((aligned(32)));

static void AESNDCallback(AESNDPB *pb, u32 state) {
    if (state == VOICE_STATE_STREAM) {
        // Wake up audio thread
        LWP_ThreadSignal(audio_queue);
    }
}

static void *AudioThread(void *arg) {
    while (thread_running) {
        AudioDevice::ProcessAudioMixing(audio_buffer, BUFFER_SIZE / sizeof(SAMPLE_FORMAT));
        AESND_SetVoiceBuffer(aesnd_pb, audio_buffer, BUFFER_SIZE);

        LWP_ThreadSleep(audio_queue);
    }

    audio_thread_done = true;
    return NULL;
}

static void *AsyncThread(void *arg) {
    ChannelInfo *channel = (ChannelInfo *)arg;
    LoadStream(channel);

    async_running = false;
    return NULL;
}

/** (Plus) Waits for the stream-loading thread, if one still runs. */
static void JoinAsyncThread() {
    if (async_running && async_thread != LWP_THREAD_NULL)
        LWP_JoinThread(async_thread, NULL);
    async_thread  = LWP_THREAD_NULL;
    async_running = false;
}


/** Stack size of the audio thread (see AudioDevice::Init()). */
static const u32 kAudioThreadStackBytes = 64 * 1024;

bool32 AudioDevice::Init() {
    InitAudioChannels();

    // Setup AESND
    AESND_Init();
    aesnd_pb = AESND_AllocateVoice(AESNDCallback);
    AESND_SetVoiceFrequency(aesnd_pb, AUDIO_FREQUENCY);
    AESND_SetVoiceFormat(aesnd_pb, VOICE_STEREO16);
    AESND_SetVoiceStream(aesnd_pb, true);

    // Create audio thread
    thread_running    = true;
    audio_thread_done = false;
    LWP_InitQueue(&audio_queue);
    // 64 KiB of stack rather than libogc's default 8: the mixing it runs can
    // decode Ogg Vorbis (stb_vorbis), which needs more than 8 KiB.
    LWP_CreateThread(&audio_thread, AudioThread, NULL, NULL, kAudioThreadStackBytes, 67);

    // Start audio
    AESND_SetVoiceStop(aesnd_pb, false);

    return true;
}

void AudioDevice::Release() {
    AESND_SetVoiceStop(aesnd_pb, true);
    AESND_Pause(true);
    thread_running = false;
    // (Plus) The audio thread may be mixing rather than sleeping when the signal comes, and
    // then it would sleep for good (the voice is stopped: no callback wakes it again) and
    // the join below would hang the console. Signal until it has finished (at most ~1 s).
    for (int32 tries = 0; !audio_thread_done && tries < 500; ++tries) {
        LWP_ThreadSignal(audio_queue);
        usleep(2000);
    }
    if (audio_thread_done && audio_thread != LWP_THREAD_NULL)
        LWP_JoinThread(audio_thread, NULL);
    audio_thread = LWP_THREAD_NULL;
    JoinAsyncThread();
    LWP_CloseQueue(audio_queue);
    AESND_FreeVoice(aesnd_pb);

    AudioDeviceBase::Release();
}

void AudioDevice::InitAudioChannels() {
    AudioDeviceBase::InitAudioChannels();
}

void AudioDevice::HandleStreamLoad(ChannelInfo *channel, bool32 async) {
    if (async) {
        // (Plus) One loading thread at a time: a quick track change waits for the previous load.
        JoinAsyncThread();
        async_running = true;
        if (LWP_CreateThread(&async_thread, AsyncThread, channel, NULL, 0, 67) != 0) {
            async_running = false;
            LoadStream(channel);
        }
    } else {
        LoadStream(channel);
    }
}