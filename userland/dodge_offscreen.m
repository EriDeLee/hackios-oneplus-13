/* Standalone diagnostic. No layer, drawable, display registration or file IO. */
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "dodge_offscreen.h"

static BOOL
render(id<MTLCommandQueue> queue, id<MTLTexture> patch, id<MTLTexture> output,
    struct dodge_image_case image, unsigned generation, uint32_t *storage)
{
	uint32_t tile[DODGE_PATCH * DODGE_PATCH];
	for (unsigned y = 0; y < DODGE_PATCH; y++)
		for (unsigned x = 0; x < DODGE_PATCH; x++)
			tile[y * DODGE_PATCH + x] = dodge_texel(x, y, generation);
	[patch replaceRegion:MTLRegionMake2D(0, 0, DODGE_PATCH, DODGE_PATCH) mipmapLevel:0
	    withBytes:tile bytesPerRow:DODGE_PATCH * 4];

	MTLRenderPassDescriptor *pass = [MTLRenderPassDescriptor renderPassDescriptor];
	pass.colorAttachments[0].texture = output;
	pass.colorAttachments[0].loadAction = MTLLoadActionClear;
	pass.colorAttachments[0].storeAction = MTLStoreActionStore;
	pass.colorAttachments[0].clearColor = MTLClearColorMake(!generation, 0, generation, 1);
	id<MTLCommandBuffer> cb = [queue commandBuffer];
	id<MTLRenderCommandEncoder> clear = [cb renderCommandEncoderWithDescriptor:pass];
	if (!clear) return NO;
	[clear endEncoding];
	id<MTLBlitCommandEncoder> copy = [cb blitCommandEncoder];
	if (!copy) return NO;
	struct dodge_rect rect[DODGE_RECTS];
	dodge_rects(image, generation, rect);
	for (unsigned i = 0; i < DODGE_RECTS; i++) {
		struct dodge_rect r = rect[i];
		[copy copyFromTexture:patch sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(r.sx, r.sy, 0)
		    sourceSize:MTLSizeMake(r.width, r.height, 1) toTexture:output destinationSlice:0
		    destinationLevel:0 destinationOrigin:MTLOriginMake(r.dx, r.dy, 0)];
	}
	[copy endEncoding];
	[cb commit];
	[cb waitUntilCompleted];
	if (cb.status != MTLCommandBufferStatusCompleted || cb.error) return NO;

	for (unsigned i = 0; i < image.stride * image.height + DODGE_GUARD * 2; i++)
		storage[i] = DODGE_POISON;
	[output getBytes:storage + DODGE_GUARD bytesPerRow:image.stride * 4
	    fromRegion:MTLRegionMake2D(0, 0, image.width, image.height) mipmapLevel:0];
	struct dodge_diff diff = dodge_compare(image, generation, storage);
	printf("a830: E0 %ux%u pitch %u generation %u mismatches %u guards %u first %u,%u %08x/%08x\n",
	    image.width, image.height, image.stride * 4, generation, diff.pixels, diff.guards,
	    diff.x, diff.y, (unsigned)diff.want, (unsigned)diff.got);
	return !diff.pixels && !diff.guards;
}

static id<MTLTexture>
texture(id<MTLDevice> device, unsigned width, unsigned height)
{
	MTLTextureDescriptor *desc = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatBGRA8Unorm
	    width:width height:height mipmapped:NO];
	desc.storageMode = MTLStorageModeShared;
	desc.usage = MTLTextureUsageRenderTarget | MTLTextureUsageShaderRead;
	return [device newTextureWithDescriptor:desc];
}

/* After the small warm-up, two private roots must consume at least the
 * native payload. A view of a root must not charge a second copy. */
static BOOL
allocations(id<MTLDevice> device)
{
	@autoreleasepool {
		uint64_t before = device.currentAllocatedSize;
		id<MTLTexture> a = texture(device, 1440, 3168);
		id<MTLTexture> b = texture(device, 1440, 3168);
		if (!a || !b) return NO;
		uint64_t live = device.currentAllocatedSize, payload = 1440ull * 3168 * 4;
		uint64_t total = a.allocatedSize + b.allocatedSize;
		id<MTLTexture> view = [a newTextureViewWithPixelFormat:a.pixelFormat];
		uint64_t withView = device.currentAllocatedSize;
		printf("a830: E0 memory before %llu roots %llu live %llu view %llu\n",
		    (unsigned long long)before, (unsigned long long)total,
		    (unsigned long long)live, (unsigned long long)withView);
		return view && a.allocatedSize >= payload && b.allocatedSize >= payload &&
		    live >= before && live - before >= 2 * payload &&
		    withView >= total && (withView <= live || withView - live < payload);
	}
}

int
main(int argc, const char *argv[])
{
	@autoreleasepool {
		if (argc > 2 || (argc == 2 && strcmp(argv[1], "--memory"))) return 1;
		id<MTLDevice> device = MTLCreateSystemDefaultDevice();
		if (!device || ![device isKindOfClass:NSClassFromString(@"AnnibaleMetalDevice")]) return 2;
		id<MTLCommandQueue> queue = [device newCommandQueue];
		id<MTLTexture> patch = texture(device, DODGE_PATCH, DODGE_PATCH);
		if (!queue || !patch) return 3;
		if (argc == 2 && !allocations(device)) return 7;
		for (unsigned i = 0; i < sizeof(dodge_images) / sizeof(dodge_images[0]); i++) {
			@autoreleasepool {
				struct dodge_image_case image = dodge_images[i];
				id<MTLTexture> output = texture(device, image.width, image.height);
				if (!output) return 4;
				uint32_t *storage = malloc((image.stride * image.height + DODGE_GUARD * 2) * sizeof(*storage));
				if (!storage) return 5;
				BOOL ok = render(queue, patch, output, image, 0, storage) &&
				    render(queue, patch, output, image, 1, storage);
				free(storage);
				if (!ok) return 6;
			}
		}
	}
	puts("a830: E0 readback passed");
	return 0;
}
