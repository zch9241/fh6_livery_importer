"""Build the optional Windows wheel-trial collector from local source checkouts.

Use a VS 2022 x64 developer prompt. Does not install tools or change trusted hashes.
"""
import argparse
import hashlib
import shutil
import subprocess
from pathlib import Path
from xml.sax.saxutils import escape

PRESENTMON = "95d0312ab564d89f4b98278a3501ba347259f6cb"  # GameTechDev/PresentMon v2.6.1
CEREAL = "ebef1e929807629befafbb2918ea1a08c7194554"  # USCiLab/cereal v1.3.2
OUT = Path(__file__).resolve().parents[1] / "build" / "trial-presentmon"
VERSION = "2.6.1-fh6"
NAME = f"PresentMon-{VERSION}-x64.exe"

# Build only the console and its dependencies. Exclude unused IPC, CLI and log
# drivers from the static library to avoid installing the full service toolchain.
TARGETS = r"""<Project xmlns="http://schemas.microsoft.com/developer/msbuild/2003">
  <ItemGroup Condition="'$(MSBuildProjectName)'=='CommonUtilities'">
    <ClCompile Remove="cli\CliFramework.cpp;log\DiagnosticDriver.cpp;log\Channel.cpp;log\NamedPipeMarshallSender.cpp;log\NamedPipeMarshallReceiver.cpp;pipe\CoroMutex.cpp;pipe\Pipe.cpp" />
    <ClCompile Update="log\EntryBuilder.cpp">
      <AdditionalIncludeDirectories>{cereal};%(AdditionalIncludeDirectories)</AdditionalIncludeDirectories>
    </ClCompile>
  </ItemGroup>
  <ItemGroup Condition="'$(MSBuildProjectName)'=='PresentMon'">
    <ClCompile Remove="OutputThread.cpp" />
    <ClCompile Include="$(MSBuildThisFileDirectory)OutputThread.cpp">
      <AdditionalIncludeDirectories>$(MSBuildProjectDirectory);%(AdditionalIncludeDirectories)</AdditionalIncludeDirectories>
    </ClCompile>
  </ItemGroup>
  <ItemGroup Condition="'$(MSBuildProjectName)'=='PresentData'">
    <ClCompile Remove="PresentMonTraceSession.cpp" />
    <ClCompile Include="$(MSBuildThisFileDirectory)PresentMonTraceSession.cpp">
      <AdditionalIncludeDirectories>$(MSBuildProjectDirectory);%(AdditionalIncludeDirectories)</AdditionalIncludeDirectories>
    </ClCompile>
  </ItemGroup>
  <ItemDefinitionGroup Condition="'$(MSBuildProjectName)'=='PresentMon'">
    <Link>
      <GenerateDebugInformation>false</GenerateDebugInformation>
      <AdditionalOptions>/Brepro %(AdditionalOptions)</AdditionalOptions>
    </Link>
  </ItemDefinitionGroup>
</Project>
"""


def check_tree(path, expected):
    def git(*args):
        return subprocess.check_output(["git", "-C", path, *args], text=True).strip()

    if git("rev-parse", "HEAD") != expected or git("status", "--porcelain"):
        raise SystemExit(f"Expected clean checkout of {expected} in {path}")


def patched_copy(source, old, new):
    text = source.read_text("utf-8")
    if text.count(old) != 1:
        raise SystemExit(f"Unexpected source in {source}")
    (OUT / source.name).write_text(text.replace(old, new), "utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("presentmon", type=Path)
    parser.add_argument("cereal", type=Path)
    parser.add_argument("--msbuild", default="MSBuild.exe")
    args = parser.parse_args()
    src, cereal = args.presentmon.resolve(), args.cereal.resolve()
    check_tree(src, PRESENTMON)
    check_tree(cereal, CEREAL)
    OUT.mkdir(parents=True, exist_ok=True)
    targets = OUT / "Trial.targets"
    targets.write_text(TARGETS.format(cereal=escape(str(cereal / "include"))), "utf-8")
    patched_copy(src / "PresentMon/OutputThread.cpp", "        Sleep(100);", """\
        if (args.mCSVOutput == CSVOutput::Stdout && args.mTargetPid &&
            args.mSessionName && wcsncmp(args.mSessionName, L"FH6Trial_", 9) == 0 &&
            WaitForSingleObject(pmSession->mPMConsumer->hEventsReadyEvent, 100) != WAIT_FAILED) {
            continue;
        }
        Sleep(100);""")
    patched_copy(src / "PresentData/PresentMonTraceSession.cpp",
                 "        auto status = StartTraceW(&mSessionHandle, sessionName, &sessionProps);", """\
        if (sessionName && wcsncmp(sessionName, L"FH6Trial_", 9) == 0 &&
            mPMConsumer->mFilteredProcessIds && !mPMConsumer->mTrackDisplay &&
            !mPMConsumer->mTrackGPU && !mPMConsumer->mTrackInput) {
            sessionProps.LogFileMode |= EVENT_TRACE_NO_PER_PROCESSOR_BUFFERING;
        }
        auto status = StartTraceW(&mSessionHandle, sessionName, &sessionProps);""")
    subprocess.run([
        args.msbuild, src / "PresentMon/ConsoleApplication.sln", "/m:2", "/nr:false", "/v:minimal",
        "/p:Configuration=Release", "/p:Platform=x64", "/p:VcpkgEnabled=false",
        "/p:VcpkgManifestInstall=false", f"/p:PresentMonVersion={VERSION}",
        f"/p:ForceImportBeforeCppTargets={targets}",
    ], check=True)
    binary = OUT / NAME
    shutil.copyfile(src / "PresentMon/build/Release" / NAME, binary)
    shutil.copyfile(src / "LICENSE.txt", OUT / "LICENSE.PresentMon.txt")
    shutil.copyfile(cereal / "LICENSE", OUT / "LICENSE.cereal.txt")
    print(hashlib.sha256(binary.read_bytes()).hexdigest(), binary)


if __name__ == "__main__":
    main()
