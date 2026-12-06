Function quote($argument : Text)->$quoted : Text
	var $i; $slashes; $j : Integer
	var $character : Text
	$quoted:="\""
	$slashes:=0
	For ($i; 1; Length($argument))
		$character:=Substring($argument; $i; 1)
		If (Is Windows)
			Case of
				: ($character="\\")
					$slashes+=1
				: ($character="\"")
					For ($j; 1; (2*$slashes)+1)
						$quoted+="\\"
					End for
					$quoted+="\""
					$slashes:=0
				Else
					For ($j; 1; $slashes)
						$quoted+="\\"
					End for
					$quoted+=$character
					$slashes:=0
			End case
		Else
			If (($character="\\") | ($character="\""))
				$quoted+="\\"
			End if
			$quoted+=$character
		End if
	End for
	For ($j; 1; 2*$slashes)
		$quoted+="\\"
	End for
	$quoted+="\""

Function _command($file : 4D.File; $arguments : Collection)->$result : Object
	var $command; $argument : Text
	var $value : Variant
	If (($file=Null) | ($arguments=Null))
		return New object("ok"; False; "error"; New object("code"; "invalid_argument"; "message"; "Executable File and arguments Collection are required"))
	End if
	$command:=This.quote($file.path)
	For each ($value; $arguments)
		If ((Value type($value)#Is text) & (Value type($value)#Is object))
			return New object("ok"; False; "error"; New object("code"; "invalid_argument"; "message"; "Arguments must be Text, File or Folder"))
		End if
		Case of
			: (Value type($value)=Is text)
				$argument:=$value
			: (OB Instance of($value; 4D.File))
				$argument:=File($value.platformPath; fk platform path).path
				If (Is Windows)
					$argument:=$value.platformPath
				End if
			: (OB Instance of($value; 4D.Folder))
				$argument:=Folder($value.platformPath; fk platform path).path
				If (Is Windows)
					$argument:=$value.platformPath
				End if
			Else
				return New object("ok"; False; "error"; New object("code"; "invalid_argument"; "message"; "Arguments must be Text, File or Folder"))
		End case
		If (Position(Char(0); $argument; *)>0)
			return New object("ok"; False; "error"; New object("code"; "invalid_argument"; "message"; "NUL is not permitted in process arguments"))
		End if
		$command+=" "+This.quote($argument)
	End for each
	$result:=New object("ok"; True; "command"; $command)

Function _launch($command : Text; $options : Object)->$result : Object
	var $previous : Text
	var $launchErrors : Collection
	var CLI_LastErrors : Collection
	var $worker : 4D.SystemWorker
	$previous:=Method called on error(ek local)
	CLI_LastErrors:=Null
	ON ERR CALL("_CaptureError"; ek local)
	$worker:=4D.SystemWorker.new($command; $options)
	ON ERR CALL($previous; ek local)
	$launchErrors:=CLI_LastErrors
	CLI_LastErrors:=Null
	If ($worker=Null)
		return New object("ok"; False; "error"; New object("code"; "launch_failed"; "message"; "4D could not create the system worker"; "details"; $launchErrors))
	End if
	$result:=New object("ok"; True; "worker"; $worker)

Function _outcome($worker : 4D.SystemWorker)->$result : Object
	$result:=New object("ok"; False; "stdout"; $worker.response; "stderr"; $worker.responseError; "exitCode"; $worker.exitCode)
	Case of
		: ($worker.errors#Null)
			$result.error:=New object("code"; "process_error"; "message"; "System worker execution failed"; "details"; $worker.errors)
		: ($worker.exitCode=Null)
			$result.error:=New object("code"; "process_terminated"; "message"; "Process did not exit normally (including timeout)")
		: ($worker.exitCode#0)
			$result.error:=New object("code"; "cli_error"; "message"; $worker.responseError)
		Else
			$result.ok:=True
	End case

Function execute($file : 4D.File; $arguments : Collection)->$result : Object
	var $command : Object
	var $launched : Object
	var $worker : 4D.SystemWorker
	$command:=This._command($file; $arguments)
	If (Not($command.ok))
		return $command
	End if
	$launched:=This._launch($command.command; New object("dataType"; "text"; "encoding"; "UTF-8"; "hideWindow"; True; "timeout"; 30; "currentDirectory"; $file.parent))
	If (Not($launched.ok))
		return $launched
	End if
	$worker:=$launched.worker
	$worker.closeInput()
	$worker.wait()
	$result:=This._outcome($worker)

// Generic long-running execution. $settings (all optional):
//   timeout           seconds before a stop is requested (default 30)
//   grace             seconds between a stop request and terminate() (default 5)
//   stdin             Blob or Text written to the process stdin before it is closed
//   currentDirectory  4D.Folder working directory (default: the executable's folder)
//   shouldStop        4D.Function polled while running; True requests a stop
//   onStop            4D.Function called once with the reason ("timeout"/"cancelled")
//                     when a stop is requested, before the grace period starts
// A process that exits by itself during the grace period reports its own status
// (with "stopped" set); one that has to be terminated reports process_timeout or
// process_cancelled and no exit code.
Function run($file : 4D.File; $arguments : Collection; $settings : Object)->$result : Object
	var $command; $launched : Object
	var $worker : 4D.SystemWorker
	var $timeout; $grace : Real
	var $directory : 4D.Folder
	var $shouldStop; $onStop : Object
	var $stdin : Variant
	var $hasStdin; $killed : Boolean
	var $started; $deadline : Integer
	var $stopped : Text
	$timeout:=30
	$grace:=5
	$hasStdin:=False
	If ($file#Null)
		$directory:=$file.parent
	End if
	If ($settings#Null)
		If ((Value type($settings.timeout)=Is real) | (Value type($settings.timeout)=Is longint))
			If ($settings.timeout>0)
				$timeout:=$settings.timeout
			End if
		End if
		If ((Value type($settings.grace)=Is real) | (Value type($settings.grace)=Is longint))
			If ($settings.grace>=0)
				$grace:=$settings.grace
			End if
		End if
		If (Value type($settings.currentDirectory)=Is object)
			If (OB Instance of($settings.currentDirectory; 4D.Folder))
				$directory:=$settings.currentDirectory
			End if
		End if
		If (Value type($settings.shouldStop)=Is object)
			If (OB Instance of($settings.shouldStop; 4D.Function))
				$shouldStop:=$settings.shouldStop
			End if
		End if
		If (Value type($settings.onStop)=Is object)
			If (OB Instance of($settings.onStop; 4D.Function))
				$onStop:=$settings.onStop
			End if
		End if
		Case of
			: (Value type($settings.stdin)=Is BLOB)
				$stdin:=$settings.stdin
				$hasStdin:=True
			: (Value type($settings.stdin)=Is text)
				$stdin:=$settings.stdin
				$hasStdin:=True
			: (Value type($settings.stdin)=Is object)
				If (OB Instance of($settings.stdin; 4D.Blob))
					$stdin:=$settings.stdin
					$hasStdin:=True
				End if
		End case
	End if
	$command:=This._command($file; $arguments)
	If (Not($command.ok))
		return $command
	End if
	// The SystemWorker's own timeout is only a backstop behind the polled bound.
	$launched:=This._launch($command.command; New object("dataType"; "text"; "encoding"; "UTF-8"; "hideWindow"; True; "timeout"; $timeout+$grace+10; "currentDirectory"; $directory))
	If (Not($launched.ok))
		return $launched
	End if
	$worker:=$launched.worker
	If ($hasStdin)
		$worker.postMessage($stdin)
	End if
	$worker.closeInput()
	$started:=Milliseconds
	$stopped:=""
	$killed:=False
	Repeat
		$worker.wait(0.25)
		If (Not($worker.terminated))
			If ($stopped="")
				If ((Milliseconds-$started)>($timeout*1000))
					$stopped:="timeout"
				Else
					If ($shouldStop#Null)
						If (Bool($shouldStop.call()))
							$stopped:="cancelled"
						End if
					End if
				End if
				If ($stopped#"")
					If ($onStop#Null)
						$onStop.call(Null; $stopped)
					End if
					$deadline:=Milliseconds+($grace*1000)
				End if
			Else
				If (Milliseconds>$deadline)
					$worker.terminate()
					$worker.wait(5)
					$killed:=True
				End if
			End if
		End if
	Until ($worker.terminated | $killed)
	$result:=This._outcome($worker)
	If ($stopped#"")
		$result.stopped:=$stopped
		If ($killed)
			$result.ok:=False
			OB REMOVE($result; "exitCode")
			$result.error:=New object("code"; "process_"+$stopped; "message"; "Process was terminated after a stop request ("+$stopped+")")
		End if
	End if
