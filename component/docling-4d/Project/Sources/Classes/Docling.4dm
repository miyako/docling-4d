// cs.docling.Docling: document conversion through the bundled docling
// adapter and the pinned upstream docling-rs engine (see
// Documentation/Classes/Docling.md). One public class; _CLI/_Process stay
// generic, _DoclingJobs is the shared job registry.

property target : Text
property _cli : cs._CLI
property _id : Text

Class constructor($target : Text)
	If ($target="")
		Case of
			: (Is macOS)
				$target:="macOS-universal"
			: (Is Windows)
				$target:="Windows-x64"
		End case
	End if
	This.target:=$target
	This._id:=Generate UUID
	This._cli:=cs._CLI.new("docling"; $target)

// MARK: - Version and capabilities

Function version()->$result : Object
	$result:=This._decodeVersion(This._cli.execute(New collection("--version")))

Function capabilities()->$result : Object
	$result:=This._decodeValue(This._cli.run(New collection("--capabilities"); New object("timeout"; 120)))
	If ($result.ok)
		$result.value.target:=This.target
	End if

// MARK: - Synchronous conversion

Function convertFile($file : Variant; $options : Variant)->$result : Object
	$result:=This._convert(This._plan("file"; $file; $options; Null))

Function convertBlob($blob : Variant; $filename : Variant; $options : Variant)->$result : Object
	$result:=This._convert(This._plan("blob"; $blob; $options; $filename))

Function convertText($text : Variant; $filename : Variant; $options : Variant)->$result : Object
	$result:=This._convert(This._plan("text"; $text; $options; $filename))

Function convertBatch($files : Variant; $options : Variant)->$result : Object
	$result:=This._convert(This._plan("files"; $files; $options; Null))

Function convertFolder($folder : Variant; $options : Variant)->$result : Object
	$result:=This._convert(This._plan("folder"; $folder; $options; Null))

// MARK: - Asynchronous conversion and jobs

// $source: File, Folder, Collection of File, Blob or Text (Blob/Text need
// options.filename). Returns {ok; jobId; status:"queued"} at once; $callback
// receives the same result object a synchronous call returns, exactly once,
// in the job's worker process.
Function convertAsync($source : Variant; $options : Variant; $callback : Variant)->$job : Object
	var $plan : Object
	var $kind; $jobId; $worker; $cancelPath; $folderPath : Text
	var $keepTemp : Boolean
	If (Value type($callback)#Is object)
		return This._error("invalid_options"; "convertAsync requires a callback Formula")
	End if
	If (Not(OB Instance of($callback; 4D.Function)))
		return This._error("invalid_options"; "convertAsync requires a callback Formula")
	End if
	$kind:=This._kind($source)
	If ($kind="")
		$plan:=This._error("invalid_input"; "convertAsync accepts a File, Folder, Collection of File, Blob or Text source")
	Else
		$plan:=This._plan($kind; $source; $options; Null)
	End if
	$cancelPath:=""
	$folderPath:=""
	$keepTemp:=False
	If ($plan.ok)
		$jobId:=$plan.jobId
		$cancelPath:=$plan.cancelPath
		$folderPath:=This._native($plan.folder)
		$keepTemp:=$plan.keepTemp
	Else
		$jobId:=Generate UUID
	End if
	$worker:="docling_job_"+$jobId
	cs._DoclingJobs.new().register($jobId; This._id; $worker; $cancelPath; $folderPath; $keepTemp)
	CALL WORKER($worker; Formula(cs.Docling.new($1)._runAsync($2; $3; $4)); This.target; $jobId; $plan; $callback)
	$job:=New object("ok"; True; "jobId"; $jobId; "status"; "queued")

Function cancel($jobId : Variant)->$cancelled : Boolean
	If (Value type($jobId)=Is text)
		$cancelled:=cs._DoclingJobs.new().cancel($jobId)
	End if

Function jobs()->$jobs : Collection
	$jobs:=cs._DoclingJobs.new().list(This._id)

// Stops every job of every Docling instance (works on a fresh instance, e.g.
// from On Exit). Waits at most $waitMs (default 15000) for workers to finish.
Function terminate($waitMs : Integer)->$result : Object
	If ($waitMs<=0)
		$waitMs:=15000
	End if
	$result:=cs._DoclingJobs.new().terminate($waitMs)

// MARK: - Internal: async worker entry

Function _runAsync($jobId : Text; $plan : Object; $callback : Object)
	var $result : Object
	var $jobs : cs._DoclingJobs
	var $previous : Text
	var CLI_LastErrors : Collection
	$jobs:=cs._DoclingJobs.new()
	If ($plan.ok)
		$result:=This._execute($plan)
	Else
		$result:=$plan
		$jobs.finish($jobId; "failed")
	End if
	// The callback runs exactly once; its own errors are contained here.
	$previous:=Method called on error(ek local)
	CLI_LastErrors:=Null
	ON ERR CALL("_CaptureError"; ek local)
	$callback.call(Null; $result)
	ON ERR CALL($previous; ek local)
	CLI_LastErrors:=Null
	$jobs.remove($jobId)
	KILL WORKER

// MARK: - Internal: execution

Function _convert($plan : Object)->$result : Object
	var $jobs : cs._DoclingJobs
	If (Not($plan.ok))
		return $plan
	End if
	$jobs:=cs._DoclingJobs.new()
	$jobs.register($plan.jobId; $plan.owner; ""; $plan.cancelPath; This._native($plan.folder); $plan.keepTemp)
	$result:=This._execute($plan)
	$jobs.remove($plan.jobId)

Function _execute($plan : Object)->$result : Object
	var $jobs : cs._DoclingJobs
	var $settings; $process : Object
	var $jobId; $cancelPath; $previous; $status : Text
	var $request : Blob
	var $started : Integer
	var CLI_LastErrors : Collection
	var $writeErrors : Collection
	$jobs:=cs._DoclingJobs.new()
	If (Not($jobs.awaitTurn($plan.jobId)))
		$result:=This._error("cancelled"; "The conversion was cancelled before it started")
		$jobs.finish($plan.jobId; "cancelled")
		This._cleanup($plan; True)
		return $result
	End if
	$started:=Milliseconds
	CONVERT FROM TEXT(JSON Stringify($plan.request); "UTF-8"; $request)
	$previous:=Method called on error(ek local)
	CLI_LastErrors:=Null
	ON ERR CALL("_CaptureError"; ek local)
	$plan.requestFile.setContent($request)
	ON ERR CALL($previous; ek local)
	$writeErrors:=CLI_LastErrors
	CLI_LastErrors:=Null
	If (($writeErrors#Null) | Not($plan.requestFile.exists))
		$result:=This._error("io_error"; "Cannot write the request file"; New object("errors"; $writeErrors))
	Else
		// Locals are copied into the formulas when they are created.
		$jobId:=$plan.jobId
		$cancelPath:=$plan.cancelPath
		$settings:=New object("timeout"; ($plan.timeoutMs/1000)+30; "grace"; 5; "currentDirectory"; $plan.folder)
		$settings.shouldStop:=Formula(cs._DoclingJobs.new().cancelled($jobId))
		$settings.onStop:=Formula(cs._DoclingJobs.new().mark($cancelPath))
		If ($plan.stdin#Null)
			$settings.stdin:=$plan.stdin
		End if
		$process:=This._cli.run(New collection("--request"; $plan.requestFile); $settings)
		If ($process.ok)
			$result:=This._materialize($process; $plan)
		Else
			$result:=This._failure($process)
		End if
	End if
	If ($result.ok)
		$result.meta.durationMs:=Milliseconds-$started
		$status:="succeeded"
	Else
		$status:="failed"
		If ($result.error.code="cancelled")
			$status:="cancelled"
		End if
	End if
	$jobs.finish($plan.jobId; $status)
	This._cleanup($plan; Not($result.ok))

// Remove the job's temporary state. An output File returned without a caller
// destination stays (with its folder) and belongs to the caller.
Function _cleanup($plan : Object; $failed : Boolean)
	var $file : 4D.File
	If ($plan.keepTemp)
		return
	End if
	If ((Not($failed)) & ($plan.output="file") & ($plan.destination=Null))
		For each ($file; New collection($plan.requestFile; $plan.folder.file("cancel")))
			If ($file.exists)
				$file.delete()
			End if
		End for each
	Else
		If ($plan.folder.exists)
			$plan.folder.delete(Delete with contents)
		End if
	End if

// MARK: - Internal: planning and validation

Function _kind($source : Variant)->$kind : Text
	$kind:=""
	Case of
		: (Value type($source)=Is BLOB)
			$kind:="blob"
		: (Value type($source)=Is text)
			$kind:="text"
		: (Value type($source)=Is collection)
			$kind:="files"
		: (Value type($source)=Is object)
			Case of
				: (OB Instance of($source; 4D.File))
					$kind:="file"
				: (OB Instance of($source; 4D.Folder))
					$kind:="folder"
				: (OB Instance of($source; 4D.Blob))
					$kind:="blob"
			End case
	End case

Function _plan($kind : Text; $source : Variant; $options : Variant; $filename : Variant)->$plan : Object
	var $checked; $settings; $input; $output; $engine; $extensions : Object
	var $name; $key; $stem; $extension; $jobId : Text
	var $batch : Boolean
	var $paths; $inputs : Collection
	var $item : Variant
	var $bytes : Blob
	var $folder; $out : 4D.Folder
	var $outFile : 4D.File
	$batch:=($kind="files") | ($kind="folder")
	$checked:=This._options($options; $batch)
	If (Not($checked.ok))
		return $checked
	End if
	$settings:=$checked.value
	// Filename hint: required for Blob/Text, meaningless elsewhere.
	$name:=""
	If (($kind="blob") | ($kind="text"))
		If (Value type($filename)=Is text)
			$name:=$filename
		Else
			If ((Value type($filename)#Is null) & (Value type($filename)#Is undefined))
				return This._error("invalid_input"; "The filename must be Text")
			End if
		End if
		If ($settings.filename#Null)
			If ($name="")
				$name:=$settings.filename
			Else
				If (Not(This._same($name; $settings.filename)))
					return This._error("invalid_options"; "options.filename differs from the filename argument"; New object("field"; "options.filename"; "value"; $settings.filename))
				End if
			End if
		End if
		If (Not(This._bareFilename($name)))
			return This._error("invalid_input"; "A file name (not a path) is required for Blob/Text input"; New object("field"; "filename"; "value"; $name))
		End if
	Else
		If ($settings.filename#Null)
			return This._error("invalid_options"; "options.filename is only valid for Blob/Text sources"; New object("field"; "options.filename"; "value"; $settings.filename))
		End if
	End if
	// Source.
	$inputs:=New collection
	Case of
		: ($kind="file")
			If (Value type($source)#Is object)
				return This._error("invalid_input"; "convertFile expects a 4D File")
			End if
			If (Not(OB Instance of($source; 4D.File)))
				return This._error("invalid_input"; "convertFile expects a 4D File")
			End if
			If (Not($source.exists))
				return This._error("invalid_input"; "The input file does not exist"; New object("path"; This._native($source)))
			End if
			$input:=New object("kind"; "file"; "path"; This._native($source))
			$inputs.push(This._native($source))
			$name:=$source.fullName
		: ($kind="blob")
			Case of
				: (Value type($source)=Is BLOB)
					$bytes:=$source
				: (Value type($source)=Is object)
					If (Not(OB Instance of($source; 4D.Blob)))
						return This._error("invalid_input"; "convertBlob expects a Blob")
					End if
					$bytes:=$source
				Else
					return This._error("invalid_input"; "convertBlob expects a Blob")
			End case
			$input:=New object("kind"; "stdin"; "filename"; $name)
		: ($kind="text")
			If (Value type($source)#Is text)
				return This._error("invalid_input"; "convertText expects Text content")
			End if
			CONVERT FROM TEXT($source; "UTF-8"; $bytes)
			$input:=New object("kind"; "stdin"; "filename"; $name)
		: ($kind="files")
			If (Value type($source)#Is collection)
				return This._error("invalid_input"; "convertBatch expects a Collection of 4D File objects")
			End if
			If ($source.length=0)
				return This._error("invalid_input"; "convertBatch expects a nonempty Collection")
			End if
			$paths:=New collection
			For each ($item; $source)
				If (Value type($item)#Is object)
					return This._error("invalid_input"; "Every batch element must be a 4D File"; New object("index"; $paths.length))
				End if
				If (Not(OB Instance of($item; 4D.File)))
					return This._error("invalid_input"; "Every batch element must be a 4D File"; New object("index"; $paths.length))
				End if
				If (Not($item.exists))
					return This._error("invalid_input"; "A batch input file does not exist"; New object("index"; $paths.length; "path"; This._native($item)))
				End if
				$paths.push(This._native($item))
			End for each
			$input:=New object("kind"; "files"; "paths"; $paths)
			$inputs:=$paths.copy()
			$name:=String($paths.length)+" files"
		: ($kind="folder")
			If (Value type($source)#Is object)
				return This._error("invalid_input"; "convertFolder expects a 4D Folder")
			End if
			If (Not(OB Instance of($source; 4D.Folder)))
				return This._error("invalid_input"; "convertFolder expects a 4D Folder")
			End if
			If (Not($source.exists))
				return This._error("invalid_input"; "The input folder does not exist"; New object("path"; This._native($source)))
			End if
			$input:=New object("kind"; "folder"; "path"; This._native($source))
			$name:=$source.fullName
		Else
			return This._error("invalid_input"; "Unsupported source")
	End case
	If ($settings.from#Null)
		$input.from:=$settings.from
	End if
	If ($settings.mimeType#Null)
		$input.mimeType:=$settings.mimeType
	End if
	// Caller destination, validated before anything is launched.
	If ($settings.destination#Null)
		If ($batch)
			If (Not($settings.destination.exists))
				return This._error("invalid_path"; "The destination folder does not exist"; New object("path"; This._native($settings.destination)))
			End if
		Else
			If (Not($settings.destination.parent.exists))
				return This._error("invalid_path"; "The destination's folder does not exist"; New object("path"; This._native($settings.destination)))
			End if
			If ($settings.destination.exists & Not($settings.overwrite))
				return This._error("invalid_path"; "The destination exists (set overwrite:true to replace it)"; New object("path"; This._native($settings.destination)))
			End if
			If ($inputs.indexOf(This._native($settings.destination))>=0)
				return This._error("invalid_path"; "The destination is the input file"; New object("path"; This._native($settings.destination)))
			End if
		End if
	End if
	// Per-job temporary directory (never inside the component).
	$jobId:=Generate UUID
	$folder:=Folder(Temporary folder; fk platform path).folder("docling-4d-"+$jobId)
	$out:=$folder.folder("out")
	If (Not($out.create()))
		return This._error("io_error"; "Cannot create the job's temporary folder"; New object("path"; This._native($folder)))
	End if
	$output:=New object("format"; $settings.to)
	If ($batch)
		$output.directory:=This._native($out)
	Else
		$extensions:=New object("md"; ".md"; "json"; ".json"; "chunks"; ".chunks.json"; "dclx"; ".dclx")
		$extension:=$extensions[$settings.to]
		$stem:=This._stem($name)
		If ($stem="")
			$stem:="document"
		End if
		$outFile:=$out.file($stem+$extension)
		$output.path:=This._native($outFile)
	End if
	$engine:=New object
	For each ($key; New collection("pages"; "ocr"; "textLayerOnly"; "tableFormer"; "ocrLang"; "images"; "strict"; "chunker"; "chunkMaxTokens"))
		If ($settings[$key]#Null)
			$engine[$key]:=$settings[$key]
		End if
	End for each
	$plan:=New object("ok"; True; "jobId"; $jobId; "owner"; This._id; "kind"; $kind; "batch"; $batch; "format"; $settings.to)
	$plan.output:=$settings.output
	$plan.destination:=$settings.destination
	$plan.overwrite:=$settings.overwrite
	$plan.keepTemp:=$settings.keepTemp
	$plan.timeoutMs:=$settings.timeoutMs
	$plan.sourceName:=$name
	$plan.inputs:=$inputs
	$plan.folder:=$folder
	$plan.out:=$out
	$plan.outFile:=$outFile
	$plan.requestFile:=$folder.file("request.json")
	$plan.cancelPath:=This._native($folder.file("cancel"))
	If (($kind="blob") | ($kind="text"))
		$plan.stdin:=$bytes
	End if
	$plan.request:=New object("protocol"; 1; "operation"; "convert"; "input"; $input; "output"; $output; "options"; $engine; "control"; New object("timeoutMs"; $settings.timeoutMs; "cancelPath"; $plan.cancelPath))
	If ($batch)
		$plan.request.operation:="batch"
	End if

// Validate the options Object in 4D before any launch (the adapter validates
// the request again). Returns {ok; value} with defaults applied, or a failure.
Function _options($options : Variant; $batch : Boolean)->$result : Object
	var $settings : Object
	var $key; $text : Text
	var $value : Variant
	var $allowed; $booleans; $texts : Collection
	$allowed:=New collection("to"; "output"; "destination"; "overwrite"; "filename"; "from"; "mimeType"; "pages"; "ocr"; "textLayerOnly"; "tableFormer"; "ocrLang"; "images"; "strict"; "chunker"; "chunkMaxTokens"; "timeoutMs"; "keepTemp")
	$booleans:=New collection("overwrite"; "ocr"; "textLayerOnly"; "tableFormer"; "strict"; "keepTemp")
	$texts:=New collection("filename"; "from"; "mimeType"; "pages"; "ocrLang"; "images"; "chunker")
	$settings:=New object
	Case of
		: ((Value type($options)=Is null) | (Value type($options)=Is undefined))
		: (Value type($options)#Is object)
			return This._error("invalid_options"; "Options must be an Object")
		Else
			For each ($key; $options)
				If (Not(This._member($key; $allowed)))
					return This._invalidOption($key; Null; "is not a supported option")
				End if
				$value:=$options[$key]
				Case of
					: ((Value type($value)=Is null) | (Value type($value)=Is undefined))
						// Null means omitted.
					: (This._member($key; $booleans))
						If (Value type($value)#Is Boolean)
							return This._invalidOption($key; $value; "must be a Boolean")
						End if
						$settings[$key]:=$value
					: (This._member($key; $texts))
						If (Value type($value)#Is text)
							return This._invalidOption($key; $value; "must be Text")
						End if
						If (($value="") | (Position(Char(0); $value; *)>0))
							return This._invalidOption($key; $value; "must be nonempty Text without NUL")
						End if
						$settings[$key]:=$value
					Else
						$settings[$key]:=$value
				End case
			End for each
	End case
	// to
	If ($settings.to=Null)
		$settings.to:="md"
	Else
		If (Value type($settings.to)#Is text)
			return This._invalidOption("to"; $settings.to; "must be Text")
		End if
		If (Not(This._member($settings.to; New collection("md"; "json"; "chunks"; "dclx"))))
			return This._error("unsupported_output"; "Output format must be md, json, chunks or dclx"; New object("field"; "options.to"; "value"; $settings.to))
		End if
	End if
	// destination
	If ($settings.destination#Null)
		If (Value type($settings.destination)#Is object)
			return This._invalidOption("destination"; Null; "must be a 4D File (a 4D Folder for batches)")
		End if
		If ($batch)
			If (Not(OB Instance of($settings.destination; 4D.Folder)))
				return This._invalidOption("destination"; Null; "must be a 4D Folder for batch/folder conversion")
			End if
		Else
			If (Not(OB Instance of($settings.destination; 4D.File)))
				return This._invalidOption("destination"; Null; "must be a 4D File")
			End if
		End if
	End if
	// output
	If ($settings.output=Null)
		If ($batch | ($settings.destination#Null))
			$settings.output:="file"
		Else
			$settings.output:="value"
		End if
	Else
		If (Value type($settings.output)#Is text)
			return This._invalidOption("output"; $settings.output; "must be Text")
		End if
		If (Not(This._member($settings.output; New collection("value"; "file"))))
			return This._invalidOption("output"; $settings.output; "must be \"value\" or \"file\"")
		End if
		If ($batch & ($settings.output="value"))
			return This._invalidOption("output"; $settings.output; "batch and folder conversion is file-based in v1")
		End if
		If (($settings.destination#Null) & ($settings.output="value"))
			return This._invalidOption("output"; $settings.output; "a destination requires output \"file\"")
		End if
	End if
	If ($settings.overwrite=Null)
		$settings.overwrite:=False
	End if
	If ($settings.keepTemp=Null)
		$settings.keepTemp:=False
	End if
	// Batch inputs carry their own extensions.
	If ($batch & (($settings.from#Null) | ($settings.mimeType#Null)))
		return This._invalidOption("from"; Null; "from/mimeType are only valid for single File/Blob/Text sources")
	End if
	If ($settings.from#Null)
		If (Not(Match regex("^[a-z0-9_]{1,32}$"; $settings.from)))
			return This._invalidOption("from"; $settings.from; "must be an upstream input format identifier such as \"pdf\"")
		End if
	End if
	If ($settings.pages#Null)
		$text:=$settings.pages
		If (Not(Match regex("^[1-9][0-9]{0,5}(-[1-9][0-9]{0,5})?$"; $text)))
			return This._invalidOption("pages"; $text; "must be a 1-based page or range such as \"3\" or \"1-5\"")
		End if
		If (Position("-"; $text)>0)
			If (Num(Substring($text; 1; Position("-"; $text)-1))>Num(Substring($text; Position("-"; $text)+1)))
				return This._invalidOption("pages"; $text; "must be a 1-based page or range such as \"3\" or \"1-5\"")
			End if
		End if
	End if
	If ($settings.ocrLang#Null)
		If (Not(Match regex("^[A-Za-z][A-Za-z0-9_+-]{0,34}$"; $settings.ocrLang)))
			return This._invalidOption("ocrLang"; $settings.ocrLang; "must be a language code such as \"en\"")
		End if
	End if
	If ($settings.images#Null)
		If (Not(This._member($settings.images; New collection("placeholder"; "embedded"))))
			return This._invalidOption("images"; $settings.images; "must be \"placeholder\" or \"embedded\"")
		End if
	End if
	If (Bool($settings.strict))
		If ($settings.to#"md")
			return This._invalidOption("strict"; True; "is only valid with to:\"md\"")
		End if
	End if
	If ($settings.chunker#Null)
		If ($settings.to#"chunks")
			return This._invalidOption("chunker"; $settings.chunker; "is only valid with to:\"chunks\"")
		End if
		If (Not(This._member($settings.chunker; New collection("hierarchical"; "hybrid"))))
			return This._invalidOption("chunker"; $settings.chunker; "must be \"hierarchical\" or \"hybrid\"")
		End if
	End if
	If ($settings.chunkMaxTokens#Null)
		If (Not(This._integer($settings.chunkMaxTokens; 1; 1000000)))
			return This._invalidOption("chunkMaxTokens"; $settings.chunkMaxTokens; "must be a positive integer (at most 1000000)")
		End if
		If ($settings.to#"chunks")
			return This._invalidOption("chunkMaxTokens"; $settings.chunkMaxTokens; "is only valid with to:\"chunks\"")
		End if
		If ($settings.chunker#Null)
			If ($settings.chunker="hierarchical")
				return This._invalidOption("chunkMaxTokens"; $settings.chunkMaxTokens; "is only valid for hybrid chunking")
			End if
		End if
	End if
	If ($settings.timeoutMs=Null)
		$settings.timeoutMs:=600000
	Else
		If (Not(This._integer($settings.timeoutMs; 1; 86400000)))
			return This._invalidOption("timeoutMs"; $settings.timeoutMs; "must be a positive integer of milliseconds (at most 86400000)")
		End if
	End if
	$result:=New object("ok"; True; "value"; $settings)

// MARK: - Internal: results

Function _materialize($process : Object; $plan : Object)->$result : Object
	var $payload; $parsed : Variant
	var $value; $meta; $pair : Object
	var $entry : Variant
	var $produced; $target : 4D.File
	var $prefix; $native; $relative; $previous : Text
	var $pairs; $values; $sources; $copyErrors : Collection
	var $bytes : Blob
	var $flag : Integer
	var CLI_LastErrors : Collection
	$payload:=This._parse($process.stdout)
	If (Value type($payload)#Is object)
		return This._malformed($process; "The adapter response is not a JSON object")
	End if
	If ((Value type($payload.protocol)#Is real) & (Value type($payload.protocol)#Is longint))
		return This._malformed($process; "The adapter response has no numeric protocol version")
	End if
	If ($payload.protocol#1)
		return This._malformed($process; "Unsupported adapter protocol version")
	End if
	If (Value type($payload.value)#Is object)
		return This._malformed($process; "The adapter response has no value object")
	End if
	$value:=$payload.value
	If ((Value type($value.format)#Is text) | (Value type($value.upstreamVersion)#Is text))
		return This._malformed($process; "The adapter response lacks format/upstreamVersion")
	End if
	If ($value.format#$plan.format)
		return This._malformed($process; "The adapter produced another format than requested")
	End if
	$result:=New object("ok"; True; "exitCode"; $process.exitCode; "stdout"; $process.stdout; "stderr"; $process.stderr)
	$meta:=New object("format"; $plan.format; "upstreamVersion"; $value.upstreamVersion; "sourceName"; $plan.sourceName)
	$flag:=0
	If ($plan.overwrite)
		$flag:=fk overwrite
	End if
	If (Not($plan.batch))
		If (Value type($value.outputPath)#Is text)
			return This._malformed($process; "The adapter response has no outputPath")
		End if
		$produced:=This._file($value.outputPath)
		If ($produced.path#$plan.outFile.path)
			return This._malformed($process; "The adapter reported an unexpected output path")
		End if
		If (Not($produced.exists))
			return This._error("io_error"; "The output file is missing"; New object("path"; $value.outputPath))
		End if
		Case of
			: ($plan.output="file")
				If ($plan.destination=Null)
					$result.value:=$produced
				Else
					$previous:=Method called on error(ek local)
					CLI_LastErrors:=Null
					ON ERR CALL("_CaptureError"; ek local)
					$produced.copyTo($plan.destination.parent; $plan.destination.fullName; $flag)
					ON ERR CALL($previous; ek local)
					$copyErrors:=CLI_LastErrors
					CLI_LastErrors:=Null
					$target:=File($plan.destination.platformPath; fk platform path)
					If (($copyErrors#Null) | Not($target.exists))
						return This._error("io_error"; "Cannot write the destination file"; New object("path"; This._native($target); "errors"; $copyErrors))
					End if
					$result.value:=$target
				End if
			: ($plan.format="md")
				$result.value:=$produced.getText("UTF-8"; Document unchanged)
			: (($plan.format="json") | ($plan.format="chunks"))
				$parsed:=This._parse($produced.getText("UTF-8"; Document unchanged))
				If (Value type($parsed)#Is object)
					return This._error("conversion_failed"; "The "+$plan.format+" output is not a JSON object")
				End if
				$result.value:=$parsed
			: ($plan.format="dclx")
				$bytes:=$produced.getContent()
				If (BLOB size($bytes)<4)
					return This._error("conversion_failed"; "The DCLX output is not a ZIP/OPC archive")
				End if
				If (($bytes{0}#80) | ($bytes{1}#75) | ($bytes{2}#3) | ($bytes{3}#4))
					return This._error("conversion_failed"; "The DCLX output is not a ZIP/OPC archive")
				End if
				$result.value:=$bytes
		End case
	Else
		If (Value type($value.outputs)#Is collection)
			return This._malformed($process; "The adapter batch response has no outputs")
		End if
		$prefix:=This._native($plan.out)
		If (Is Windows)
			$prefix+="\\"
		Else
			$prefix+="/"
		End if
		$pairs:=New collection
		$sources:=New collection
		For each ($entry; $value.outputs)
			If (Value type($entry)#Is object)
				return This._malformed($process; "A batch output entry is not an object")
			End if
			If ((Value type($entry.inputPath)#Is text) | (Value type($entry.outputPath)#Is text))
				return This._malformed($process; "A batch output entry lacks inputPath/outputPath")
			End if
			$native:=$entry.outputPath
			If (Position($prefix; $native; *)#1)
				return This._malformed($process; "A batch output is outside the job output folder")
			End if
			$produced:=This._file($native)
			If (Not($produced.exists))
				return This._error("io_error"; "A batch output file is missing"; New object("path"; $native))
			End if
			$relative:=Substring($native; Length($prefix)+1)
			If (Is Windows)
				$relative:=Replace string($relative; "\\"; "/"; *)
			End if
			$pairs.push(New object("input"; This._file($entry.inputPath); "output"; $produced; "relative"; $relative))
			$sources.push($entry.inputPath)
		End for each
		$values:=New collection
		If ($plan.destination=Null)
			For each ($pair; $pairs)
				$values.push(New object("input"; $pair.input; "output"; $pair.output))
			End for each
		Else
			// All-or-nothing: check every target before copying any.
			For each ($pair; $pairs)
				$target:=$plan.destination.file($pair.relative)
				If ($target.exists & Not($plan.overwrite))
					return This._error("invalid_path"; "A destination file exists (set overwrite:true to replace it)"; New object("path"; This._native($target)))
				End if
				If ($sources.indexOf(This._native($target))>=0)
					return This._error("invalid_path"; "A destination file is a batch input"; New object("path"; This._native($target)))
				End if
			End for each
			For each ($pair; $pairs)
				$target:=$plan.destination.file($pair.relative)
				$previous:=Method called on error(ek local)
				CLI_LastErrors:=Null
				ON ERR CALL("_CaptureError"; ek local)
				$target.parent.create()
				$pair.output.copyTo($target.parent; $target.fullName; $flag)
				ON ERR CALL($previous; ek local)
				$copyErrors:=CLI_LastErrors
				CLI_LastErrors:=Null
				$target:=File($target.platformPath; fk platform path)
				If (($copyErrors#Null) | Not($target.exists))
					return This._error("io_error"; "Cannot write a destination file"; New object("path"; This._native($target); "errors"; $copyErrors))
				End if
				$values.push(New object("input"; $pair.input; "output"; $target))
			End for each
		End if
		$result.value:=$values
	End if
	$result.meta:=$meta

// Map a process failure to the component error contract. Adapter failures
// arrive as one protocol JSON object on stderr; their code is kept.
Function _failure($process : Object)->$result : Object
	var $payload : Variant
	var $code; $message : Text
	var $details : Object
	$result:=New object("ok"; False; "stdout"; ""; "stderr"; "")
	If (Value type($process.stdout)=Is text)
		$result.stdout:=$process.stdout
	End if
	If (Value type($process.stderr)=Is text)
		$result.stderr:=$process.stderr
	End if
	If ((Value type($process.exitCode)=Is real) | (Value type($process.exitCode)=Is longint))
		$result.exitCode:=$process.exitCode
	End if
	$details:=New object
	If ($process.error#Null)
		$details.process:=$process.error
	End if
	If ($process.stopped#Null)
		$details.stopped:=$process.stopped
	End if
	$code:="malformed_protocol"
	$message:="The adapter failed without a valid protocol error"
	If ($process.error#Null)
		Case of
			: ($process.error.code="missing_executable")
				$code:="missing_binary"
				$message:="The docling adapter executable is missing from the component resources"
			: (($process.error.code="unsupported_architecture") | ($process.error.code="unsupported_platform"))
				$code:="unsupported_platform"
				$message:=$process.error.message
			: (($process.error.code="launch_failed") | ($process.error.code="process_error"))
				$code:="launch_failed"
				$message:="The docling adapter could not be started"
			: ($process.error.code="process_timeout")
				$code:="timeout"
				$message:="The conversion exceeded its time limit"
			: ($process.error.code="process_cancelled")
				$code:="cancelled"
				$message:="The conversion was cancelled"
			: ($process.error.code="process_terminated")
				$code:="conversion_failed"
				$message:="The docling adapter did not exit normally"
			: ($process.error.code="invalid_argument")
				$code:="invalid_input"
				$message:=$process.error.message
			: ($process.error.code="cli_error")
				$payload:=This._parse($result.stderr)
				If (This._protocolError($payload))
					$code:=$payload.error.code
					$message:=$payload.error.message
					$details.adapterError:=$payload.error
					If (Value type($payload.error.details)=Is object)
						If ($payload.error.details.upstreamExitCode#Null)
							$details.upstreamExitCode:=$payload.error.details.upstreamExitCode
						End if
					End if
				End if
		End case
	End if
	$result.error:=New object("code"; $code; "message"; $message; "details"; $details)

Function _protocolError($payload : Variant)->$valid : Boolean
	$valid:=False
	If (Value type($payload)=Is object)
		If ((Value type($payload.protocol)=Is real) | (Value type($payload.protocol)=Is longint))
			If ($payload.protocol=1)
				If (Value type($payload.error)=Is object)
					If ((Value type($payload.error.code)=Is text) & (Value type($payload.error.message)=Is text))
						$valid:=($payload.error.code#"")
					End if
				End if
			End if
		End if
	End if

Function _malformed($process : Object; $reason : Text)->$result : Object
	$result:=New object("ok"; False; "stdout"; ""; "stderr"; ""; "error"; New object("code"; "malformed_protocol"; "message"; $reason))
	If (Value type($process.stdout)=Is text)
		$result.stdout:=$process.stdout
	End if
	If (Value type($process.stderr)=Is text)
		$result.stderr:=$process.stderr
	End if
	If ((Value type($process.exitCode)=Is real) | (Value type($process.exitCode)=Is longint))
		$result.exitCode:=$process.exitCode
	End if

// {"protocol":1,"version":"x.y.z"}: value is that payload.
Function _decodeVersion($process : Object)->$result : Object
	var $payload : Variant
	If (Not($process.ok))
		return This._failure($process)
	End if
	$payload:=This._parse($process.stdout)
	If (Value type($payload)#Is object)
		return This._malformed($process; "The adapter response must be a JSON object")
	End if
	If ((Value type($payload.protocol)#Is real) & (Value type($payload.protocol)#Is longint))
		return This._malformed($process; "Unsupported adapter protocol version")
	End if
	If (($payload.protocol#1) | (Value type($payload.version)#Is text))
		return This._malformed($process; "Unsupported adapter protocol version")
	End if
	$result:=$process
	$result.value:=$payload

// {"protocol":1,"value":{...}}: value is the inner object.
Function _decodeValue($process : Object)->$result : Object
	var $payload : Variant
	If (Not($process.ok))
		return This._failure($process)
	End if
	$payload:=This._parse($process.stdout)
	If (Value type($payload)#Is object)
		return This._malformed($process; "The adapter response must be a JSON object")
	End if
	If ((Value type($payload.protocol)#Is real) & (Value type($payload.protocol)#Is longint))
		return This._malformed($process; "Unsupported adapter protocol version")
	End if
	If (($payload.protocol#1) | (Value type($payload.value)#Is object))
		return This._malformed($process; "Unsupported adapter protocol version")
	End if
	$result:=$process
	$result.value:=$payload.value

// MARK: - Internal: helpers

Function _parse($text : Variant)->$value : Variant
	var $previous : Text
	var $errors : Collection
	var CLI_LastErrors : Collection
	If (Value type($text)#Is text)
		return Null
	End if
	$previous:=Method called on error(ek local)
	CLI_LastErrors:=Null
	ON ERR CALL("_CaptureError"; ek local)
	$value:=JSON Parse($text)
	ON ERR CALL($previous; ek local)
	$errors:=CLI_LastErrors
	CLI_LastErrors:=Null
	If ($errors#Null)
		$value:=Null
	End if

Function _error($code : Text; $message : Text; $details : Object)->$result : Object
	$result:=New object("ok"; False; "stdout"; ""; "stderr"; ""; "error"; New object("code"; $code; "message"; $message))
	If ($details#Null)
		$result.error.details:=$details
	End if

Function _invalidOption($key : Text; $value : Variant; $why : Text)->$result : Object
	var $details : Object
	$details:=New object("field"; "options."+$key)
	If ((Value type($value)=Is text) | (Value type($value)=Is real) | (Value type($value)=Is longint) | (Value type($value)=Is Boolean))
		$details.value:=$value
	End if
	$result:=This._error("invalid_options"; "options."+$key+" "+$why; $details)

// Case- and diacritic-exact membership (4D "=" is not).
Function _member($value : Text; $set : Collection)->$found : Boolean
	var $item : Text
	$found:=False
	For each ($item; $set)
		If (This._same($value; $item))
			$found:=True
		End if
	End for each

Function _same($left : Text; $right : Text)->$same : Boolean
	$same:=False
	If (Length($left)=Length($right))
		If (Length($left)=0)
			$same:=True
		Else
			$same:=(Position($right; $left; *)=1)
		End if
	End if

Function _integer($value : Variant; $minimum : Real; $maximum : Real)->$valid : Boolean
	$valid:=False
	If ((Value type($value)=Is real) | (Value type($value)=Is longint))
		If ($value=Int($value))
			$valid:=($value>=$minimum) & ($value<=$maximum)
		End if
	End if

Function _bareFilename($name : Text)->$valid : Boolean
	var $i; $code : Integer
	$valid:=(Length($name)>0) & (Length($name)<=255) & ($name#".") & ($name#"..")
	If ($valid)
		For ($i; 1; Length($name))
			$code:=Character code(Substring($name; $i; 1))
			If (($code<32) | ($code=127) | ($code=47) | ($code=92))
				$valid:=False
			End if
		End for
	End if

Function _stem($name : Text)->$stem : Text
	var $i : Integer
	$stem:=$name
	For ($i; Length($name); 2; -1)
		If (Substring($name; $i; 1)=".")
			$stem:=Substring($name; 1; $i-1)
			return
		End if
	End for

// Absolute native path of a File/Folder (POSIX on macOS), without a trailing
// separator for folders.
Function _native($item : Object)->$path : Text
	If (Is Windows)
		$path:=$item.platformPath
	Else
		If (OB Instance of($item; 4D.Folder))
			$path:=Folder($item.platformPath; fk platform path).path
		Else
			$path:=File($item.platformPath; fk platform path).path
		End if
	End if
	If (Length($path)>1)
		If ((Substring($path; Length($path); 1)="/") | (Substring($path; Length($path); 1)="\\"))
			$path:=Substring($path; 1; Length($path)-1)
		End if
	End if

Function _file($path : Text)->$file : 4D.File
	If (Is Windows)
		$file:=File($path; fk platform path)
	Else
		$file:=File($path; fk posix path)
	End if
