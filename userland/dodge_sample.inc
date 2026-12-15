/* Standalone, on-device library only. The renderer ships these two entry
 * points in 23G90. No Apple module is embedded in the executable. */
#include "dodge_sample_oracle.h"
#include "dodge_pm4_trial.h"
#include <mach/mach_time.h>

typedef unsigned (*DodgePairControl)(void *, unsigned, unsigned);

struct dodge_pair {
	void *device;
	DodgePairControl control;
	unsigned long long sequence;
	bool (*active)(unsigned long long);
	bool (*record)(const char *);
};

struct dodge_cost {
	uint64_t commit, total;
};

static BOOL
read_target(id<MTLTexture> texture, id<MTLTexture> comparison,
    struct dodge_image_case image, unsigned gen, unsigned target)
{
	unsigned words = target == 1 ? 2 : 1;
	size_t count = (size_t)image.stride * image.height * words + 2 * DODGE_GUARD;
	uint32_t *storage = malloc(count * sizeof(*storage));
	if (!storage) return NO;
	uint32_t *other = comparison ? malloc(count * sizeof(*other)) : NULL;
	BOOL ok = !comparison || other;
	for (unsigned side = 0; ok && side < (comparison ? 2u : 1u); side++) {
		uint32_t *p = side ? other : storage;
		for (size_t i = 0; i < count; i++) p[i] = DODGE_POISON;
		[(side ? comparison : texture) getBytes:p + DODGE_GUARD bytesPerRow:image.stride * words * 4
		    fromRegion:MTLRegionMake2D(0, 0, image.width, image.height) mipmapLevel:0];
		struct dodge_diff diff = dodge_sample_compare(image, gen, target, p);
		ok = !diff.pixels && !diff.guards;
		if (ok && side) ok = !memcmp(storage, other, count * sizeof(*storage));
		if (!comparison || !ok)
			printf("a830: E1 %ux%u generation %u target %u side %u mismatches %u guards %u first %u,%u %08x/%08x\n",
			    image.width, image.height, gen, target, side, diff.pixels, diff.guards, diff.x, diff.y,
			    (unsigned)diff.want, (unsigned)diff.got);
	}
	free(other);
	free(storage);
	return ok;
}

static MTLRenderPassDescriptor *
sample_pass(id<MTLDevice> device, struct dodge_image_case image)
{
	MTLTextureDescriptor *desc = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatBGRA8Unorm
	    width:image.width height:image.height mipmapped:NO];
	desc.storageMode = MTLStorageModeShared;
	desc.usage = MTLTextureUsageRenderTarget | MTLTextureUsageShaderRead;
	MTLRenderPassDescriptor *pass = [MTLRenderPassDescriptor renderPassDescriptor];
	const MTLClearColor clears[] = {{1, 1, 1, 1}, {.25, .5, .75, 1}, {0, 1, 0, 1}, {0, 0, 0, 1}};
	for (unsigned i = 0; i < 4; i++) {
		desc.pixelFormat = i == 1 ? MTLPixelFormatRGBA16Float : MTLPixelFormatBGRA8Unorm;
		id<MTLTexture> out = [device newTextureWithDescriptor:desc];
		if (!out) return nil;
		pass.colorAttachments[i].texture = out;
		pass.colorAttachments[i].clearColor = clears[i];
		pass.colorAttachments[i].loadAction = MTLLoadActionClear;
		pass.colorAttachments[i].storeAction = MTLStoreActionStore;
	}
	return pass;
}

static BOOL
sample_size(id<MTLDevice> device, id<MTLCommandQueue> queue, id<MTLRenderPipelineState> pipeline,
    struct dodge_image_case image, const struct dodge_pair *pair, unsigned shape)
{
	MTLTextureDescriptor *desc = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA32Float
	    width:8 height:8 mipmapped:NO];
	desc.storageMode = MTLStorageModeShared;
	desc.usage = MTLTextureUsageShaderRead;
	id<MTLTexture> source = [device newTextureWithDescriptor:desc];
	MTLRenderPassDescriptor *passes[] = {sample_pass(device, image), pair ? sample_pass(device, image) : nil};
	if (!passes[0] || (pair && !passes[1])) return NO;
	for (unsigned i = 0; pair && i < 4; i++)
		if (passes[0].colorAttachments[i].texture == passes[1].colorAttachments[i].texture) return NO;
	/* Both constant arguments are direct, at nonzero offsets. The mesh
	 * has 21,600 indices like the two observed poster passes. */
	id<MTLBuffer> positions = [device newBufferWithLength:64 + 16 * DODGE_VERTICES options:MTLResourceStorageModeShared];
	id<MTLBuffer> uv = [device newBufferWithLength:64 + 8 * DODGE_VERTICES options:MTLResourceStorageModeShared];
	id<MTLBuffer> indices = [device newBufferWithLength:64 + 4 * DODGE_ELEMENTS options:MTLResourceStorageModeShared];
	if (!source || !positions.contents || !uv.contents || !indices.contents) return NO;
	/* Warm both paths, then reverse the order across matched pairs.
	 * Each path has independent output storage. Change the source and
	 * scissor every round so a stale target fails even at identical sizes. */
	for (unsigned round = 0; round < (pair ? DODGE_PAIR_ROUNDS + 1u : 2u); round++) {
		@autoreleasepool {
			unsigned gen = (round + !!pair) & 1u;
			unsigned width = pair ? dodge_pair_width(shape) : (gen ? 4u : 2u);
			bool reverse = pair && (round == 2 || round == 3);
			struct dodge_cost cost[2] = {0};
			float ramp[8 * 8 * 4];
			dodge_ramp(ramp, gen);
			[source replaceRegion:MTLRegionMake2D(0, 0, 8, 8) mipmapLevel:0
			    withBytes:ramp bytesPerRow:8 * 4 * sizeof(float)];
			float *xy = (float *)positions.contents + 16, *st = (float *)uv.contents + 16;
			if (width) {
				dodge_mesh(xy, st, (uint8_t *)indices.contents + 64, gen, width == 4);
			} else {
				dodge_quad(xy, st, gen);
			}
			MTLSamplerDescriptor *sd = [[MTLSamplerDescriptor alloc] init];
			sd.minFilter = sd.magFilter = gen ? MTLSamplerMinMagFilterLinear : MTLSamplerMinMagFilterNearest;
			sd.sAddressMode = sd.tAddressMode = MTLSamplerAddressModeClampToEdge;
			id<MTLSamplerState> sampler = [device newSamplerStateWithDescriptor:sd];
			if (!sampler) return NO;
			for (unsigned j = 0; j < (pair ? 2u : 1u); j++) {
				unsigned side = j ^ reverse;
				unsigned mode = side ? DODGE_PAIR_NATIVE : round ? DODGE_PAIR_MESA : DODGE_PAIR_CHECK;
				if (pair && (!pair->active(pair->sequence) || !pair->control(pair->device, mode, shape)))
					return NO;
				uint64_t began = mach_absolute_time();
				id<MTLCommandBuffer> cb = [queue commandBuffer];
				id<MTLRenderCommandEncoder> enc = [cb renderCommandEncoderWithDescriptor:passes[side]];
				if (!enc) {
					if (pair) pair->control(pair->device, DODGE_PAIR_END, shape);
					return NO;
				}
				[enc setRenderPipelineState:pipeline];
				[enc setVertexBuffer:positions offset:64 atIndex:0];
				[enc setVertexBuffer:uv offset:64 atIndex:1];
				[enc setFragmentTexture:source atIndex:0];
				[enc setFragmentSamplerState:sampler atIndex:0];
				[enc setScissorRect:(MTLScissorRect){3 + 4 * gen, 5, image.width - 8 - 4 * gen, image.height - 12}];
				if (width)
					[enc drawIndexedPrimitives:MTLPrimitiveTypeTriangle indexCount:DODGE_ELEMENTS
					    indexType:(width == 4 ? MTLIndexTypeUInt32 : MTLIndexTypeUInt16)
					    indexBuffer:indices indexBufferOffset:64];
				else
					[enc drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:6];
				[enc endEncoding];
				[cb commit];
				uint64_t sent = mach_absolute_time();
				[cb waitUntilCompleted];
				uint64_t done = mach_absolute_time();
				if (pair && !pair->control(pair->device, DODGE_PAIR_END, shape)) return NO;
				if (cb.status != MTLCommandBufferStatusCompleted || cb.error || sent <= began || done < sent)
					return NO;
				cost[side] = (struct dodge_cost){sent - began, done - began};
				/* Check the real Mesa packet and all four Mesa outputs
				 * before any native emission for this shape. */
				if (pair && !round && !side)
					for (unsigned i = 0; i < 4; i++)
						if (!read_target(passes[0].colorAttachments[i].texture, nil, image, gen, i)) return NO;
			}
			for (unsigned i = 0; i < 4; i++) {
				id<MTLTexture> other = pair ? passes[1].colorAttachments[i].texture : nil;
				if (!read_target(passes[0].colorAttachments[i].texture, other, image, gen, i)) return NO;
			}
			if (pair) {
				char line[176];
				snprintf(line, sizeof(line), "a830-pair v1 case %llu %u %u %u %u %llu %llu %llu %llu",
				    pair->sequence, shape, round, width, (unsigned)reverse,
				    (unsigned long long)cost[0].commit, (unsigned long long)cost[0].total,
				    (unsigned long long)cost[1].commit, (unsigned long long)cost[1].total);
				if (!pair->record(line)) return NO;
			}
		}
	}
	return YES;
}

static int
sample_reference(id<MTLDevice> device, id<MTLCommandQueue> queue, const struct dodge_pair *pair)
{
	NSData *data = [NSData dataWithContentsOfFile:
	    @"/System/Library/Extensions/AppleMetalGLRenderer.bundle/default.metallib"];
	if (data.length != 1189460 || memcmp(data.bytes, "MTLB", 4)) return 10;
	dispatch_data_t metal = dispatch_data_create(data.bytes, data.length, NULL, DISPATCH_DATA_DESTRUCTOR_DEFAULT);
	if (!metal) return 11;
	id<MTLLibrary> library = [device newLibraryWithData:metal error:NULL];
	if (!library) return 12;
	MTLRenderPipelineDescriptor *pd = [[MTLRenderPipelineDescriptor alloc] init];
	pd.vertexFunction = [library newFunctionWithName:@"texturedVertex2D"];
	pd.fragmentFunction = [library newFunctionWithName:@"texturedFragment2DFloat"];
	if (!pd.vertexFunction || !pd.fragmentFunction) return 13;
	for (unsigned i = 0; i < 4; i++) {
		MTLRenderPipelineColorAttachmentDescriptor *a = pd.colorAttachments[i];
		a.pixelFormat = i == 1 ? MTLPixelFormatRGBA16Float : MTLPixelFormatBGRA8Unorm;
		a.writeMask = i == 1 ? MTLColorWriteMaskNone : i == 2 ? MTLColorWriteMaskRed : MTLColorWriteMaskAll;
		if (!i) {
			a.blendingEnabled = YES;
			a.sourceRGBBlendFactor = a.sourceAlphaBlendFactor = MTLBlendFactorOne;
			a.destinationRGBBlendFactor = a.destinationAlphaBlendFactor = MTLBlendFactorOneMinusSourceAlpha;
		}
	}
	id<MTLRenderPipelineState> ps = [device newRenderPipelineStateWithDescriptor:pd error:NULL];
	if (!ps) return 14;
	for (unsigned i = 0; i < (pair ? (unsigned)DODGE_PAIR_SHAPES : 2u); i++) {
		@autoreleasepool {
			struct dodge_image_case image = (pair ? i / 3 : i) ? dodge_images[2] : (struct dodge_image_case){64, 64, 80};
			if (!sample_size(device, queue, ps, image, pair, i)) return 15 + (int)i;
		}
	}
	puts("a830: E1 sampling, blend, masks and mesh passed");
	return 0;
}
