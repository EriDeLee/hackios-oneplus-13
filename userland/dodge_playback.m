/* Used only by the finite, opt-in RAM test helper. */
#import <AVFAudio/AVFAudio.h>
#import <Foundation/Foundation.h>

void dodge_media_wait(unsigned ms)
{
	/* AVAudioSession publishes route and level changes on the main
	 * run loop. A blocked test thread can keep reading a cached value. */
	@autoreleasepool {
		NSDate *limit = [NSDate dateWithTimeIntervalSinceNow:ms / 1000.0];
		[[NSRunLoop currentRunLoop] runUntilDate:limit];
		if (limit.timeIntervalSinceNow > 0) [NSThread sleepUntilDate:limit];
	}
}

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
