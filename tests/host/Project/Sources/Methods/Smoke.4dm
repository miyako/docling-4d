//%attributes = {"invisible":true}
var $ignored : Integer
var $parameter; $target; $quote; $expected : Text
var $request; $result; $report; $job; $argument; $payload : Object
var $tool : cs.docling.Docling
var $requestFile; $statusFile; $renamedExecutable; $table; $dclx; $argRequest; $argOutput : 4D.File
var $fixtures; $work; $batchOut; $folderIn : 4D.Folder
var $invalid : Variant
var $name : Text
var $bytes : Blob
var HOST_StatusFile : 4D.File
var HOST_Phase : Text
var HOST_PreviousHandler : Text
$ignored:=Get database parameter(User param value; $parameter)
If (Is Windows)
	$requestFile:=File($parameter; fk platform path)
Else
	$requestFile:=File($parameter; fk posix path)
End if
$request:=JSON Parse($requestFile.getText())
If (Is Windows)
	$statusFile:=File($request.status; fk platform path)
	$fixtures:=Folder($request.fixtures; fk platform path)
Else
	$statusFile:=File($request.status; fk posix path)
	$fixtures:=Folder($request.fixtures; fk posix path)
End if
$statusFile.setText("{\"success\":false,\"phase\":\"starting\"}")
HOST_StatusFile:=$statusFile
HOST_Phase:="constructor"
HOST_PreviousHandler:=Method called on error(ek local)
ON ERR CALL("Host_error"; ek local)
$target:="macOS-universal"
$quote:=" ' \""
If (Is Windows)
	$target:="Windows-x64"
	// Double quotes are invalid in Windows file names.
	$quote:=""
End if
$tool:=cs.docling.Docling.new($target)
$report:=New object("success"; True; "finished"; False; "cases"; New collection)
$report.compiled:=$tool._cli.compiled
If ($request.expectCompiled#$report.compiled)
	$report.success:=False
End if
$work:=$requestFile.parent.folder("work 日本語"+$quote)
$work.create()
$table:=$fixtures.file("table.pdf")
Use (Storage)
	Storage.hostAsync:=New shared object("counts"; New shared object; "results"; New shared object)
End use

HOST_Phase:="renamed executable"
If (Is Windows)
	$renamedExecutable:=File($request.executable; fk platform path)
Else
	$renamedExecutable:=File($request.executable; fk posix path)
End if
$report.renamedExecutable:=cs.docling._Process.new().execute($renamedExecutable; New collection("--version"))
If (Not($report.renamedExecutable.ok))
	$report.success:=False
End if

HOST_Phase:="version and capabilities"
$result:=$tool.version()
$report.version:=$result
If (Not($result.ok))
	$report.success:=False
Else
	If ($result.value.version#"0.1.10")
		$report.success:=False
	End if
End if
$result:=$tool.capabilities()
$report.capabilities:=$result
If (Not($result.ok))
	$report.success:=False
End if

// Feature cases: every one must be a complete success (checked by the runner).
HOST_Phase:="feature cases"
$report.cases.push(Host_summary($tool.convertFile($table)))
$report.cases.push(Host_summary($tool.convertFile($table; New object("to"; "json"))))
$report.cases.push(Host_summary($tool.convertFile($fixtures.file("headers.docx"); New object("to"; "chunks"; "chunker"; "hybrid"; "chunkMaxTokens"; 64))))
$report.cases.push(Host_summary($tool.convertFile($fixtures.file("scanned.pdf"))))
$bytes:=$table.getContent()
$report.cases.push(Host_summary($tool.convertBlob($bytes; "table.pdf")))
$report.cases.push(Host_summary($tool.convertText($fixtures.file("notes.md").getText("UTF-8"; Document unchanged); "notes.md")))
$report.cases.push(Host_summary($tool.convertFile($table; New object("to"; "dclx"))))
$dclx:=$work.file("cache 日本語"+$quote+".dclx")
$report.cases.push(Host_summary($tool.convertFile($table; New object("to"; "dclx"; "destination"; $dclx))))
$report.cases.push(Host_summary($tool.convertFile($dclx)))
$batchOut:=$work.folder("batch out")
$batchOut.create()
$report.cases.push(Host_summary($tool.convertBatch(New collection($fixtures.file("headers.docx"); $fixtures.file("notes.md")); New object("destination"; $batchOut))))
$folderIn:=$work.folder("folder in")
$folderIn.folder("sub").create()
$fixtures.file("notes.md").copyTo($folderIn)
$fixtures.file("page.html").copyTo($folderIn)
$fixtures.file("headers.docx").copyTo($folderIn.folder("sub"))
$report.cases.push(Host_summary($tool.convertFolder($folderIn)))
$report.cases.push(Host_summary($tool.convertFile($fixtures.file("speech.wav"))))
$job:=$tool.convertAsync($table; Null; Formula(Host_asyncDone("async"; $1)))
$report.asyncHandle:=$job
$report.cases.push(Host_awaitAsync("async"; 900000))
For each ($result; $report.cases)
	If ($result.ok#True)
		$report.success:=False
	End if
End for each

HOST_Phase:="negative cases"
$report.invalidOptions:=$tool.convertFile($table; New object("to"; "json"; "strict"; True))
$report.unknownOption:=$tool.convertFile($table; New object("bogus"; 1))
$report.unsupportedOutput:=$tool.convertFile($table; New object("to"; "html"))
$report.corrupt:=$tool.convertFile($fixtures.file("corrupt.pdf"))
$report.missingFilename:=$tool.convertBlob($bytes; "")
$report.batchValue:=$tool.convertBatch(New collection($table); New object("output"; "value"))
$report.destinationExists:=$tool.convertFile($table; New object("to"; "dclx"; "destination"; $dclx))
$report.textAsFile:=$tool.convertFile($table.path)
For each ($name; New collection("invalidOptions"; "unknownOption"; "unsupportedOutput"; "corrupt"; "missingFilename"; "batchValue"; "destinationExists"; "textAsFile"))
	If ($report[$name].ok#False)
		$report.success:=False
	End if
End for each

HOST_Phase:="cancellation"
$job:=$tool.convertAsync($fixtures.file("scanned.pdf"); Null; Formula(Host_asyncDone("cancel"; $1)))
$report.cancelled:=$tool.cancel($job.jobId)
$report.cancel:=Host_awaitAsync("cancel"; 120000)
$report.cancelUnknown:=$tool.cancel("no-such-job")

HOST_Phase:="terminate"
$job:=$tool.convertAsync($fixtures.file("scanned.pdf"); Null; Formula(Host_asyncDone("terminate"; $1)))
$report.terminate:=cs.docling.Docling.new().terminate(60000)
$report.terminated:=Host_awaitAsync("terminate"; 120000)
// Exactly once: no late second callback.
DELAY PROCESS(Current process; 120)
$report.callbackCounts:=OB Copy(Storage.hostAsync.counts)
$report.jobsAfter:=$tool.jobs()
$report.terminateIdle:=cs.docling.Docling.new().terminate(1000)

HOST_Phase:="missing executable"
$result:=cs.docling._CLI.new("missing-cli"; $target).execute(New collection("--version"))
$report.missing:=$result
If ($result.error.code#"missing_executable")
	$report.success:=False
End if
$result:=cs.docling.Docling.new("unsupported-arm-target").version()
$report.unsupported:=$result
If ($result.error.code#"unsupported_platform")
	$report.success:=False
End if
HOST_Phase:="launch failure"
$result:=cs.docling._Process.new().execute($requestFile; New collection)
$report.launch:=$result
If ($result.error.code#"launch_failed")
	$report.success:=False
End if

HOST_Phase:="malformed protocol"
$report.protocol:=$tool._decodeVersion(New object("ok"; True; "stdout"; "not json"; "stderr"; ""; "exitCode"; 0))
$report.protocolTypes:=New collection
For each ($name; New collection("{\"protocol\":true,\"version\":\"invalid\"}"; "{\"protocol\":false,\"version\":\"invalid\"}"))
	$report.protocolTypes.push($tool._decodeVersion(New object("ok"; True; "stdout"; $name; "stderr"; ""; "exitCode"; 0)))
End for each
$report.protocolNull:=$tool._decodeVersion(New object("ok"; True; "stdout"; "{\"protocol\":null,\"version\":\"invalid\"}"; "stderr"; ""; "exitCode"; 0))
$report.protocolScalars:=New collection
For each ($name; New collection("true"; "false"; "null"; "1"; "[]"))
	$report.protocolScalars.push($tool._decodeVersion(New object("ok"; True; "stdout"; $name; "stderr"; ""; "exitCode"; 0)))
End for each
$report.adapterGarbage:=$tool._failure(New object("ok"; False; "stdout"; ""; "stderr"; "panic"; "exitCode"; 1; "error"; New object("code"; "cli_error"; "message"; "panic")))

HOST_Phase:="File argument"
// A request file in a Unicode/quote path, passed as a 4D File argument.
$argRequest:=$work.file("request 日本語"+$quote+".json")
$argOutput:=$work.file("argument output.md")
$argument:=New object("protocol"; 1; "operation"; "convert"; "input"; New object("kind"; "file"); "output"; New object("format"; "md"))
If (Is Windows)
	$argument.input.path:=$fixtures.file("notes.md").platformPath
	$argument.output.path:=$argOutput.platformPath
Else
	$argument.input.path:=File($fixtures.file("notes.md").platformPath; fk platform path).path
	$argument.output.path:=File($argOutput.platformPath; fk platform path).path
End if
$argRequest.setText(JSON Stringify($argument))
$result:=cs.docling._CLI.new("docling"; $target).execute(New collection("--request"; $argRequest))
$report.fileArgument:=$result
$report.fileRoundTrip:=False
If ($result.ok)
	$payload:=JSON Parse($result.stdout)
	$report.fileRoundTrip:=($payload.value.outputPath=$argument.output.path) & $argOutput.exists
End if
If (Not($report.fileRoundTrip))
	$report.success:=False
End if
HOST_Phase:="Folder argument"
// The adapter rejects a folder as request file and names the path it received.
$result:=cs.docling._CLI.new("docling"; $target).execute(New collection("--request"; $work))
$report.folderArgument:=$result
$expected:=Folder($work.platformPath; fk platform path).path
If (Is Windows)
	$expected:=$work.platformPath
End if
$report.folderRoundTrip:=False
If (Num($result.exitCode)=2)
	$payload:=JSON Parse($result.stderr)
	$report.folderRoundTrip:=(String($payload.error.details.path)=$expected)
End if
If (Not($report.folderRoundTrip))
	$report.success:=False
End if

$report.rejectedArguments:=New collection
HOST_Phase:="scalar arguments"
For each ($invalid; New collection(123; 1.25; True; False; Null; Current date; Current time; New collection; New object))
	$result:=cs.docling._Process.new().execute($requestFile; New collection($invalid))
	$report.rejectedArguments.push(New object("type"; Value type($invalid); "result"; $result))
	If ($result.ok | ($result.error.code#"invalid_argument"))
		$report.success:=False
	End if
End for each
$report.rejectedNul:=New collection
HOST_Phase:="NUL arguments"
For each ($name; New collection(Char(0)+"prefix"; "middle"+Char(0)+"suffix"; "trailing"+Char(0)))
	$result:=cs.docling._Process.new().execute($requestFile; New collection($name))
	$report.rejectedNul.push($result)
	If ($result.ok | ($result.error.code#"invalid_argument"))
		$report.success:=False
	End if
End for each
$report.missingFile:=cs.docling._Process.new().execute(Null; New collection)
$report.missingArguments:=cs.docling._Process.new().execute($requestFile; Null)
If ($report.missingFile.ok | ($report.missingFile.error.code#"invalid_argument"))
	$report.success:=False
End if
If ($report.missingArguments.ok | ($report.missingArguments.error.code#"invalid_argument"))
	$report.success:=False
End if
$report.finished:=True
ON ERR CALL(HOST_PreviousHandler; ek local)
$statusFile.setText(JSON Stringify($report))
HOST_StatusFile:=Null
HOST_Phase:=""
HOST_PreviousHandler:=""
QUIT 4D
