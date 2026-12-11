/**
  Zero-write XNU loader stage 0 for OnePlus 13 (dodge / SM8750).

  Starts loader.efi from RAM after console init. The watchdog is paused during
  BDS discovery, then re-enabled for the handoff. Diagnostics stay in RAM.

  SPDX-License-Identifier: BSD-2-Clause-Patent
**/

#include <Uefi.h>

#include <Library/BaseLib.h>
#include <Library/BaseMemoryLib.h>
#include <Library/MemoryAllocationLib.h>
#include <Library/PrintLib.h>
#include <Library/UefiBootServicesTableLib.h>
#include <Library/UefiRuntimeServicesTableLib.h>

#include <Protocol/GraphicsOutput.h>

#include "XnuLoader.h"

#define LOG_SIZE  SIZE_256KB

STATIC CHAR8  *mLog;
STATIC UINTN   mLogLen;

VOID
EFIAPI
XnuLog (
  IN CONST CHAR8 *Format,
  ...)
{
  VA_LIST Marker;

  if (mLog == NULL || mLogLen >= LOG_SIZE - 512) {
    return;
  }

  VA_START (Marker, Format);
  mLogLen += AsciiVSPrint (mLog + mLogLen, LOG_SIZE - mLogLen, Format, Marker);
  VA_END (Marker);
}

#define READ_SYSREG(Name) ({ UINT64 _Value; __asm__ volatile ("mrs %0, " #Name : "=r" (_Value)); _Value; })

STATIC
BOOLEAN
Mapped (
  IN UINT64 Address)
{
  UINT64 El, Par;

  __asm__ volatile ("mrs %0, CurrentEL" : "=r" (El));
  if (El == 4) {
    __asm__ volatile ("at s1e1r, %1; isb; mrs %0, par_el1" : "=r" (Par) : "r" (Address) : "memory");
  } else {
    __asm__ volatile ("at s1e2r, %1; isb; mrs %0, par_el1" : "=r" (Par) : "r" (Address) : "memory");
  }

  return (Par & BIT0) == 0;
}

STATIC
UINT64
SmcCall (
  IN UINT64 X0,
  IN UINT64 X1,
  IN UINT64 X2)
{
  register UINT64 x0 __asm__ ("x0") = X0;
  register UINT64 x1 __asm__ ("x1") = X1;
  register UINT64 x2 __asm__ ("x2") = X2;

  __asm__ volatile ("smc #0" : "+r" (x0), "+r" (x1), "+r" (x2)
                    : : "x3", "x4", "x5", "x6", "x7", "x8", "x9", "x10", "x11", "x12", "x13", "x14", "x15", "x16", "x17");
  return x0;
}

#define VIRT_WDT_CONTROL  0x86000005ULL
#define VIRT_WDT_STATUS   0x86000006ULL
#define VIRT_WDT_PET      0x86000007ULL
#define VIRT_WDT_SETTIME  0x86000008ULL

EFI_STATUS
XnuLogInit ()
{
  if (mLog == NULL) {
    mLog = AllocateZeroPool (LOG_SIZE);
  }

  return mLog != NULL ? EFI_SUCCESS : EFI_OUT_OF_RESOURCES;
}

/* Strictly no storage writes in zero-write RAM-boot mode. */
VOID
XnuLogFlush ()
{
}

STATIC
VOID
ConfigureWatchdog (
  IN UINT64 TimeoutMs,
  IN UINT64 ControlBits)
{
  UINT64 SetTime = SmcCall (VIRT_WDT_SETTIME, TimeoutMs, TimeoutMs);
  UINT64 Control = SmcCall (VIRT_WDT_CONTROL, ControlBits, 0);
  UINT64 Pet     = SmcCall (VIRT_WDT_PET, 0, 0);
  UINT64 Status  = SmcCall (VIRT_WDT_STATUS, 0, 0);

  XnuLog ("[vwdt] status=%lx set_time=%lx control=%lx pet=%lx\n", Status, SetTime, Control, Pet);
}

VOID
WdtNeutralize ()
{
  ConfigureWatchdog (0xfff0, 0);
}

STATIC
VOID
ShowStage (
  IN CHAR16 *Message)
{
  if (gST->ConOut != NULL && gST->ConOut->OutputString != NULL) {
    gST->ConOut->OutputString (gST->ConOut, Message);
  }
}

STATIC
VOID
LogCpu ()
{
  XnuLog ("[cpu]\n");
  XnuLog ("CurrentEL=%lx\n", READ_SYSREG (CurrentEL) >> 2);
  XnuLog ("MIDR_EL1=%016lx\n", READ_SYSREG (MIDR_EL1));
  XnuLog ("MPIDR_EL1=%016lx\n", READ_SYSREG (MPIDR_EL1));
  XnuLog ("ID_AA64MMFR0_EL1=%016lx\n", READ_SYSREG (ID_AA64MMFR0_EL1));
  XnuLog ("CNTFRQ_EL0=%ld\n", READ_SYSREG (CNTFRQ_EL0));
}

STATIC
VOID
LogDisplay ()
{
  EFI_STATUS                    Status;
  EFI_GRAPHICS_OUTPUT_PROTOCOL *Gop;

  XnuLog ("[display]\n");

  Status = gBS->LocateProtocol (&gEfiGraphicsOutputProtocolGuid, NULL, (VOID **)&Gop);
  if (EFI_ERROR (Status)) {
    XnuLog ("gop=missing status=%r\n", Status);
    return;
  }
  if (Gop == NULL || Gop->Mode == NULL || Gop->Mode->Info == NULL) {
    XnuLog ("gop=mode unavailable\n");
    return;
  }

  XnuLog ("fb_base=%lx fb_size=%lx\n", Gop->Mode->FrameBufferBase, (UINT64)Gop->Mode->FrameBufferSize);
  XnuLog ("width=%d height=%d stride=%d format=%d\n",
       Gop->Mode->Info->HorizontalResolution, Gop->Mode->Info->VerticalResolution,
       Gop->Mode->Info->PixelsPerScanLine, Gop->Mode->Info->PixelFormat);
}

STATIC
VOID
LogPayload (
  IN BOOLEAN PayloadMapped)
{
  XnuLog ("[payload]\n");
  XnuLog ("base=%lx mapped=%d", (UINT64)XNU_PAYLOAD_BASE, PayloadMapped);

  if (PayloadMapped) {
    XNU_PAYLOAD_HEADER *Header = (XNU_PAYLOAD_HEADER *)XNU_PAYLOAD_BASE;

    XnuLog (" magic=%08x size=%x\n", Header->Magic, Header->Size);
  } else {
    XnuLog ("\n");
  }
}

STATIC
VOID
StartPayloadLoader ()
{
  XNU_PAYLOAD_HEADER *Header = (XNU_PAYLOAD_HEADER *)XNU_PAYLOAD_BASE;
  UINT8              *Cursor;
  UINT8              *End;

  if (!Mapped ((UINT64)XNU_PAYLOAD_BASE) ||
      Header->Magic != XNU_PAYLOAD_MAGIC || Header->Size > XNU_PAYLOAD_MAX_SIZE) {
    return;
  }

  Cursor = (UINT8 *)(Header + 1);
  End    = Cursor + Header->Size;

  while (Cursor + sizeof (XNU_PAYLOAD_ENTRY) <= End) {
    XNU_PAYLOAD_ENTRY *Entry = (XNU_PAYLOAD_ENTRY *)Cursor;

    if (Entry->Name[0] == 0) {
      break;
    }

    if (AsciiStrnCmp (Entry->Name, "loader.efi", sizeof (Entry->Name)) == 0) {
      EFI_HANDLE Handle;
      EFI_STATUS Status = gBS->LoadImage (FALSE, gImageHandle, NULL, Entry + 1, Entry->Size, &Handle);

      XnuLog ("[loader] LoadImage(size=%x)=%r\n", Entry->Size, Status);
      if (!EFI_ERROR (Status)) {
        ShowStage (L"dodge: entering xnuloader\r\n");
        Status = gBS->StartImage (Handle, NULL, NULL);
        XnuLog ("[loader] StartImage=%r\n", Status);
      }

      return;
    }

    Cursor += sizeof (XNU_PAYLOAD_ENTRY) + ALIGN_VALUE (Entry->Size, 16);
  }
}

VOID
XnuLoaderMain ()
{
  BOOLEAN PayloadMapped;

  (VOID)XnuLogInit ();
  XnuLog ("== XNULOADER STAGE0 (zero-write) ==\n");
  ConfigureWatchdog (60000, 3);  /* Bound diagnostics and LoadImage/StartImage until the loader takes over. */
  ShowStage (L"dodge: UEFI stage 0\r\n");

  PayloadMapped = Mapped ((UINT64)XNU_PAYLOAD_BASE);
  LogPayload (PayloadMapped);
  LogCpu ();
  LogDisplay ();

  // Normally does not return
  StartPayloadLoader ();

  // Nothing started: stall briefly then cold-reboot back to Android.
  ShowStage (L"dodge: loader returned; restarting\r\n");
  gBS->Stall (30 * 1000 * 1000);
  gRT->ResetSystem (EfiResetCold, EFI_SUCCESS, 0, NULL);
}
