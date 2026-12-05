// Process-wide registry of Docling conversion jobs.
//
// State lives in Storage.docling_4d (a shared object group): every read-modify-
// write happens inside Use(...)/End use, so job workers, callers and
// terminate() can run in different processes. Entries hold only sharable
// scalars (Text/Boolean/Real): no OS process IDs, no SystemWorker handles.
//
//   jobs[jobId] = {jobId; owner; seq; status; createdAt; startedAt; finishedAt;
//                  cancel; worker; cancelPath; folderPath; keepTemp}
//
// status: queued -> running -> succeeded | failed | cancelled. An entry is
// removed once its result has been delivered.

Function get registry()->$registry : Object
	If (Storage.docling_4d=Null)
		Use (Storage)
			If (Storage.docling_4d=Null)
				Storage.docling_4d:=New shared object("seq"; 0; "jobs"; New shared object)
			End if
		End use
	End if
	$registry:=Storage.docling_4d

Function register($jobId : Text; $owner : Text; $worker : Text; $cancelPath : Text; $folderPath : Text; $keepTemp : Boolean)
	var $registry : Object
	$registry:=This.registry
	Use ($registry)
		$registry.seq:=$registry.seq+1
		$registry.jobs[$jobId]:=New shared object("jobId"; $jobId; "owner"; $owner; "seq"; $registry.seq; "status"; "queued"; "createdAt"; Timestamp; "cancel"; False; "worker"; $worker; "cancelPath"; $cancelPath; "folderPath"; $folderPath; "keepTemp"; $keepTemp)
	End use

Function cancelled($jobId : Text)->$cancelled : Boolean
	var $job : Object
	$job:=This.registry.jobs[$jobId]
	If ($job=Null)
		// Removed by terminate(): treat as cancelled.
		$cancelled:=True
	Else
		$cancelled:=Bool($job.cancel)
	End if

// Wait until no earlier queued/running job of the same owner remains: one
// active conversion per Docling instance. Returns False when the job was
// cancelled (or removed) while it waited.
Function awaitTurn($jobId : Text)->$ready : Boolean
	var $registry; $job; $other : Object
	var $key : Text
	var $blocked; $stop : Boolean
	$registry:=This.registry
	Repeat
		$blocked:=False
		$stop:=False
		Use ($registry)
			$job:=$registry.jobs[$jobId]
			If ($job=Null)
				$stop:=True
			Else
				If ($job.cancel)
					$stop:=True
				Else
					For each ($key; $registry.jobs)
						$other:=$registry.jobs[$key]
						If ($other.owner=$job.owner)
							If ($other.seq<$job.seq)
								If (($other.status="queued") | ($other.status="running"))
									$blocked:=True
								End if
							End if
						End if
					End for each
					If (Not($blocked))
						$job.status:="running"
						$job.startedAt:=Timestamp
					End if
				End if
			End if
		End use
		If ($blocked & Not($stop))
			DELAY PROCESS(Current process; 15)
		End if
	Until (Not($blocked) | $stop)
	$ready:=Not($stop)

Function finish($jobId : Text; $status : Text)
	var $registry; $job : Object
	$registry:=This.registry
	Use ($registry)
		$job:=$registry.jobs[$jobId]
		If ($job#Null)
			$job.status:=$status
			$job.finishedAt:=Timestamp
		End if
	End use

Function remove($jobId : Text)
	var $registry : Object
	$registry:=This.registry
	Use ($registry)
		If ($registry.jobs[$jobId]#Null)
			OB REMOVE($registry.jobs; $jobId)
		End if
	End use

// Request cancellation; the running adapter sees the marker file and stops
// the engine, the 4D side polls the flag. Returns True for a known, not yet
// finished job.
Function cancel($jobId : Text)->$cancelled : Boolean
	var $registry; $job : Object
	var $path : Text
	$registry:=This.registry
	$cancelled:=False
	$path:=""
	Use ($registry)
		$job:=$registry.jobs[$jobId]
		If ($job#Null)
			If (($job.status="queued") | ($job.status="running"))
				If (Not($job.cancel))
					$job.cancel:=True
					$cancelled:=True
				End if
				$path:=$job.cancelPath
			End if
		End if
	End use
	If ($path#"")
		This.mark($path)
	End if

Function mark($path : Text)
	var $marker : 4D.File
	If ($path#"")
		If (Is Windows)
			$marker:=File($path; fk platform path)
		Else
			$marker:=File($path; fk posix path)
		End if
		If ($marker.parent.exists)
			$marker.setText("cancel")
		End if
	End if

Function list($owner : Text)->$jobs : Collection
	var $registry; $job; $summary : Object
	var $key : Text
	var $rows : Collection
	$registry:=This.registry
	$rows:=New collection
	Use ($registry)
		For each ($key; $registry.jobs)
			$job:=$registry.jobs[$key]
			If (($owner="") | ($job.owner=$owner))
				$summary:=New object("jobId"; $job.jobId; "status"; $job.status; "createdAt"; $job.createdAt; "seq"; $job.seq)
				If ($job.startedAt#Null)
					$summary.startedAt:=$job.startedAt
				End if
				If ($job.finishedAt#Null)
					$summary.finishedAt:=$job.finishedAt
				End if
				$rows.push($summary)
			End if
		End for each
	End use
	$jobs:=New collection
	For each ($summary; $rows.orderBy("seq asc"))
		OB REMOVE($summary; "seq")
		$jobs.push($summary)
	End for each

// Cancel every job of every Docling instance, wait a finite time for their
// workers to deliver results, then stop what remains.
Function terminate($waitMs : Integer)->$result : Object
	var $registry; $job : Object
	var $key : Text
	var $ids; $remaining : Collection
	var $started : Integer
	$registry:=This.registry
	$ids:=New collection
	Use ($registry)
		For each ($key; $registry.jobs)
			$ids.push($key)
		End for each
	End use
	For each ($key; $ids)
		This.cancel($key)
	End for each
	$started:=Milliseconds
	Repeat
		$remaining:=New collection
		Use ($registry)
			For each ($key; $registry.jobs)
				$remaining.push($key)
			End for each
		End use
		If ($remaining.length>0)
			DELAY PROCESS(Current process; 15)
		End if
	Until (($remaining.length=0) | ((Milliseconds-$started)>$waitMs))
	For each ($key; $remaining)
		$job:=$registry.jobs[$key]
		If ($job#Null)
			$job:=OB Copy($job)
		End if
		This.remove($key)
		If ($job#Null)
			If ($job.worker#"")
				KILL WORKER($job.worker)
			End if
			If (Not(Bool($job.keepTemp)) & ($job.folderPath#""))
				This.discard($job.folderPath)
			End if
		End if
	End for each
	$result:=New object("ok"; True; "cancelled"; $ids.length; "forced"; $remaining.length)

Function discard($path : Text)
	var $folder : 4D.Folder
	If ($path#"")
		If (Is Windows)
			$folder:=Folder($path; fk platform path)
		Else
			$folder:=Folder($path; fk posix path)
		End if
		If ($folder.exists)
			$folder.delete(Delete with contents)
		End if
	End if
