/* Used only by the finite, opt-in RAM test helper. */
#import <AVFAudio/AVFAudio.h>

unsigned dodge_media_level(void)
{
	@autoreleasepool {
		float volume = [AVAudioSession sharedInstance].outputVolume;
		return volume >= 0 && volume <= 1 ? (unsigned)(volume * 10000 + 0.5f) : 10001;
	}
}

int dodge_media_session(int active)
{
	@autoreleasepool {
		AVAudioSession *session = [AVAudioSession sharedInstance];
		NSError *error = nil;
		if (active && ![session setCategory:AVAudioSessionCategoryPlayback error:&error])
			return error ? (int)error.code : -1;
		if (![session setActive:active != 0 error:&error])
			return error ? (int)error.code : -2;
		return 0;
	}
}
